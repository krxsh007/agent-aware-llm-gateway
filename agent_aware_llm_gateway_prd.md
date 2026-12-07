# Product Requirements Document: Agent-Aware LLM Gateway

## 1. Executive Summary

### 1.1 Problem Statement
Multi-turn LLM agent loops repeatedly send long system prompts, tool schemas, and accumulated conversation histories. Modern inference engines (such as vLLM Automatic Prefix Caching and `llama.cpp` prompt caching) reuse KV-cache blocks across requests only when the leading token sequence matches exactly. In practice, subtle application bugs—leading timestamps, non-deterministic JSON tool schema ordering, dynamic RAG injections above static blocks, or mid-history mutations—silently invalidate the KV cache, triggering full prefill recomputation, spiking Time-To-First-Token (TTFT), and multiplying compute costs.

### 1.2 Product Vision
Build an OpenAI-compatible, production-grade **Agent-Aware LLM Gateway** that sits in front of one or more inference servers (`llama-server` / Ollama locally; vLLM on GPU for benchmarks). The service delivers core backend gateway infrastructure (streaming proxy, API key auth, atomic Redis rate limiting, circuit breakers, observability) alongside its differentiating capability: **real-time prefix-cache diagnostics, turn-over-turn trajectory diffing, opt-in prompt canonicalization, and prefix-aware upstream routing**.

### 1.3 Goals & Success Metrics
| Metric | Target | Measurement Method |
|---|---|---|
| Gateway Added Latency (Overhead) | p50 <= 5 ms, p99 <= 20 ms | Locust benchmark vs. direct mock/upstream call |
| Client Disconnect Cancellation | Upstream stream aborted within <= 250 ms | Automated disconnect test asserting upstream slot release |
| Rate Limit Accuracy Under Concurrency | 0% quota overrun under 100+ concurrent requests | Concurrent burst test against Redis Lua bucket |
| Cache Diagnostic Precision | Exact token divergence offset (+/- 0 tokens) against target tokenizer | Unit tests with synthetic multi-turn agent trajectories |
| Cache Optimization Impact | Measurable TTFT drop and >= 70% cached-token recovery on broken agent prompts | Before/after vLLM APC benchmark with `X-Cache-Optimize: true` |
| Upstream Failure Containment | Circuit opens after threshold; zero cascading hangs | Fault-injection suite (5xx, stalls, timeouts) |

### 1.4 Non-Goals (Out of Scope)
* Custom GPU inference kernels or speculative decoding engines.
* Semantic / embedding-based response caching.
* Multi-region distributed consensus or billing payment processing.
* Full multi-tenant RBAC/SSO (API key and admin key auth only).

---

## 2. Tech Stack

| Layer | Technology | Rationale |
|---|---|---|
| Language & Runtime | Python 3.11+ (3.11 / 3.12) | Mature `asyncio` ecosystem, strong typing, native AI library compatibility |
| Web Framework | FastAPI + Uvicorn + Pydantic v2 | High-throughput ASGI async streaming, strict schema validation, lifespan hooks |
| Async HTTP Client | `httpx.AsyncClient` | Connection pooling, granular timeouts, native async SSE streaming & cancellation |
| Primary Database | PostgreSQL 16 + SQLAlchemy 2.0 (async) + `asyncpg` | High-performance non-blocking relational storage for keys, logs, and diagnostics |
| Migrations | Alembic | Versioned, reproducible schema migrations |
| Cache & Rate Limiting | Redis 7 + `redis.asyncio` + Lua scripts | Sub-millisecond atomic token-bucket operations and rolling session state |
| Tokenization | `tiktoken` + HuggingFace `tokenizers` | Exact token-level prefix hashing and divergence offset calculation |
| Observability | `prometheus-client`, `structlog`, Python `contextvars` | Prometheus metrics scraping and request-scoped structured JSON logging |
| Testing & Load Testing | `pytest`, `pytest-asyncio`, `respx`, `Locust` | Async unit/integration tests, deterministic HTTP mocking, streaming load benchmarks |
| Containers & CI | Docker (multi-stage), Docker Compose, GitHub Actions | Reproducible local dev, service-container CI, deployable demo |
| Inference Engines | `llama-server` (`llama.cpp`) / Ollama (local dev); `vLLM` (Colab/Kaggle GPU benchmarks) | Local CPU/Apple Silicon iteration with production GPU APC validation |
| Dashboard (Optional) | React 18+, TypeScript, Vite, Tailwind CSS, Recharts | Lightweight admin UI for keys, usage metrics, and token-level cache diffs |

---

## 3. System Architecture & Repository Layout

### 3.1 Request Lifecycle
1. **Ingress & Context Setup:** Assign `X-Request-ID`, bind to `contextvars`, record start monotonic timestamp.
2. **Authentication:** Extract `Authorization: Bearer <key>`, compute SHA-256 hash, validate against cached/PostgreSQL `api_keys` using constant-time comparison.
3. **Cache Analysis & Optional Canonicalization:**
   * Inspect request payload for static cache-busting patterns.
   * If `X-Cache-Optimize: true`, apply deterministic canonicalization transforms (sorted tool schemas, hoisted volatile fields).
   * Render prompt via chat template / serializer, tokenize, compute 256-token and 512-token block-aligned prefix hashes.
   * Fetch prior turn state from Redis (by `api_key_id` + `X-Session-ID`) to calculate turn-over-turn divergence offset and wasted prefill tokens.
4. **Rate Limit Reservation (Phase 1):** Atomically check RPM and reserve estimated prompt + max completion tokens in Redis via Lua script. Return `429 Too Many Requests` with `Retry-After` if exhausted.
5. **Prefix-Aware Upstream Selection:** Filter healthy/closed-circuit upstreams; select worker via bounded-load consistent hashing on the prefix hash.
6. **Streaming / Non-Streaming Proxy:**
   * Inject `stream_options: {"include_usage": true}` for streamed requests (and optional `cache_salt` for vLLM tenant isolation).
   * Retry safely only on connection/5xx errors *before* the first byte is written to the client.
   * Stream SSE chunks immediately; watch for client disconnect (`asyncio.CancelledError` / ASGI disconnect) and abort upstream request immediately.
   * Measure Time-To-First-Token (TTFT) on the first content chunk and extract final `usage` (including `prompt_tokens_details.cached_tokens`).
7. **Post-Stream Reconciliation & Off-Path Persistence (Phase 2):**
   * Reconcile actual tokens used vs. reserved tokens in Redis (refund unused tokens or deduct overrun).
   * Update rolling session prefix state in Redis.
   * Enqueue `request_logs` and `cache_diagnostics` records to an in-memory async batch writer for PostgreSQL.
   * Update Prometheus counters, histograms, and gauges.

### 3.2 Repository Structure
Strict module boundaries enable independent development and testing:

```text
llm-gateway/
├── app/
│   ├── main.py                      # FastAPI app factory, lifespan, middleware registration
│   ├── config.py                    # Pydantic BaseSettings (env vars, upstream config)
│   ├── schemas/
│   │   ├── openai.py                # ChatCompletionRequest, StreamChunk, Usage models
│   │   ├── admin.py                 # Key CRUD, usage summary, cache report DTOs
│   │   └── internal.py              # RequestContext, CacheAnalysisResult, UpstreamTarget
│   ├── api/
│   │   ├── v1_proxy.py              # POST /v1/chat/completions, GET /v1/models
│   │   ├── admin.py                 # /admin/keys, /admin/usage, /admin/cache-reports
│   │   └── health.py                # /health/live, /health/ready, /metrics
│   ├── auth/
│   │   ├── hashing.py               # Key generation, SHA-256 hashing, constant-time verify
│   │   └── dependency.py            # FastAPI dependencies for API key & Admin key auth
│   ├── db/
│   │   ├── session.py               # Async engine, sessionmaker, pool config
│   │   ├── models.py                # SQLAlchemy ORM models
│   │   ├── repositories.py          # Data access queries for keys, logs, diagnostics
│   │   └── batch_writer.py          # Async queue + periodic/size-triggered bulk inserter
│   ├── ratelimit/
│   │   ├── redis_client.py          # Shared redis.asyncio client lifecycle
│   │   ├── lua_scripts.py           # Atomic reserve & reconcile Lua scripts
│   │   ├── limiter.py               # Token bucket service wrapper
│   │   └── token_counter.py         # Streamed usage extraction + disconnect estimator
│   ├── reliability/
│   │   ├── retry.py                 # Pre-first-byte exponential backoff with jitter
│   │   ├── circuit_breaker.py       # Per-upstream Closed/Open/Half-Open state machine
│   │   ├── health_checker.py        # Background upstream health probe loop
│   │   └── shutdown.py              # SIGTERM handler and active stream draining tracker
│   ├── proxy/
│   │   ├── http_client.py           # Shared httpx.AsyncClient pool & granular timeouts
│   │   ├── sse.py                   # SSE line parser, chunk forwarder, TTFT tracker
│   │   └── service.py               # End-to-end proxy orchestration & disconnect propagation
│   ├── cache_analyzer/
│   │   ├── tokenizer.py             # Tokenizer registry (tiktoken + HF tokenizers)
│   │   ├── patterns.py              # Static cache-busting pattern detectors
│   │   ├── diff_engine.py           # Rolling Redis session store + turn-over-turn diffing
│   │   ├── canonicalizer.py         # Opt-in deterministic prompt/tool schema rewriter
│   │   └── router.py                # Bounded-load consistent hashing over prefix hashes
│   └── observability/
│       ├── logging.py               # structlog JSON setup + contextvars binding
│       └── metrics.py               # Prometheus Counters, Histograms, Gauges
├── alembic/
│   ├── env.py
│   └── versions/
├── mock_upstream/
│   └── server.py                    # Controllable mock OpenAI SSE server (simulates TTFT, APC, faults)
├── tests/
│   ├── conftest.py
│   ├── unit/
│   ├── integration/
│   └── stress/
├── loadtests/
│   ├── locustfile.py                # Streaming TTFT, concurrency, rate-limit & disconnect tasks
│   └── benchmark_vllm.py            # Automated before/after APC benchmark script
├── dashboard/                       # Optional React + Vite + TS frontend
├── docker/
│   ├── Dockerfile                   # Multi-stage production image
│   └── docker-compose.yml           # Gateway, Postgres, Redis, Prometheus, Mock/Ollama
├── .github/workflows/ci.yml
├── pyproject.toml
└── PLAN.md
```

---

## 4. Detailed Interface Contracts

### 4.1 External HTTP API

#### `POST /v1/chat/completions`
* **Request Headers:**
  * `Authorization: Bearer <api_key>` (required)
  * `X-Session-ID: <string>` (optional; enables turn-over-turn trajectory diffing)
  * `X-Cache-Optimize: true | false` (optional; default `false`; enables active auto-canonicalization)
* **Request Body:** Standard OpenAI Chat Completions payload (`model`, `messages`, `tools`, `stream`, `max_tokens`, `temperature`, etc.).
* **Response Headers:**
  * `X-Request-ID`: UUID v4 trace identifier
  * `X-Upstream-ID`: Selected backend worker ID
  * `X-Cache-Status`: `HIT_ESTIMATED | PARTIAL_HIT | MISS | COLD_SESSION`
  * `X-Cache-Divergence-Token`: Integer token index where prefix diverged from previous turn (if session active)
  * `X-Cache-Patterns-Detected`: Comma-separated list of detected rule IDs (e.g., `UNSORTED_TOOL_SCHEMA,LEADING_TIMESTAMP`)
  * `X-Cache-Optimized`: `true | false`
  * `X-RateLimit-Remaining-Tokens`: Remaining token budget
  * `X-RateLimit-Reset`: Unix epoch seconds until refill
* **Response Body:** OpenAI-compatible JSON (`stream: false`) or `text/event-stream` SSE (`stream: true`).

#### `GET /v1/models`
* Aggregates available models from configured healthy upstreams in OpenAI list format.

#### Admin Endpoints (Protected by `X-Admin-Key`)
* `POST /admin/keys`: Create API key (returns plaintext key **once**, stores SHA-256 hash). Params: `name`, `rate_limit_tpm`, `rate_limit_rpm`, `burst_tokens`.
* `GET /admin/keys`: List API keys (prefix, limits, status, created_at; never full key or hash).
* `DELETE /admin/keys/{key_id}`: Soft-revoke key (`is_active = false`, `revoked_at = now()`).
* `GET /admin/usage`: Query params `key_id`, `from`, `to`. Returns total requests, prompt tokens, completion tokens, estimated vs. engine cached tokens, estimated cost, p50/p95/p99 TTFT.
* `GET /admin/cache-reports`: Query params `key_id`, `session_id`, `from`, `to`. Returns cache hit rate (estimated & engine-reported), breakdown of detected cache-busting patterns by frequency and wasted prefill tokens, and TTFT comparison (`cache_optimized=true` vs `false`).

#### Operational Endpoints
* `GET /health/live`: Returns `200 OK` if process event loop is responsive.
* `GET /health/ready`: Verifies PostgreSQL, Redis, and at least one healthy upstream; returns `200 OK` or `503 Service Unavailable`.
* `GET /metrics`: Prometheus text exposition endpoint.

### 4.2 Database Schema (PostgreSQL)

#### Table: `api_keys`
| Column | Type | Constraints |
|---|---|---|
| `id` | `UUID` | Primary Key |
| `name` | `VARCHAR(128)` | Not Null |
| `key_prefix` | `VARCHAR(16)` | Not Null (e.g., `gw_live_a1b2`) |
| `key_hash` | `CHAR(64)` | Unique, Not Null, Indexed (SHA-256 hex) |
| `rate_limit_tpm` | `INTEGER` | Not Null (tokens per minute) |
| `rate_limit_rpm` | `INTEGER` | Not Null (requests per minute) |
| `burst_tokens` | `INTEGER` | Not Null (token bucket max capacity) |
| `is_active` | `BOOLEAN` | Not Null, Default `true` |
| `created_at` | `TIMESTAMPTZ` | Not Null, Default `now()` |
| `revoked_at` | `TIMESTAMPTZ` | Nullable |

#### Table: `request_logs`
| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGSERIAL` | Primary Key |
| `request_id` | `UUID` | Unique, Not Null |
| `api_key_id` | `UUID` | FK -> `api_keys.id`, Indexed |
| `session_id` | `VARCHAR(128)` | Nullable, Indexed |
| `model` | `VARCHAR(128)` | Not Null |
| `upstream_id` | `VARCHAR(64)` | Not Null |
| `status_code` | `SMALLINT` | Not Null |
| `stream` | `BOOLEAN` | Not Null |
| `prompt_tokens` | `INTEGER` | Not Null |
| `completion_tokens` | `INTEGER` | Not Null |
| `estimated_cached_tokens` | `INTEGER` | Not Null, Default `0` |
| `engine_cached_tokens` | `INTEGER` | Nullable (populated when upstream reports `cached_tokens`) |
| `ttft_ms` | `DOUBLE PRECISION` | Nullable |
| `total_latency_ms` | `DOUBLE PRECISION` | Not Null |
| `gateway_overhead_ms` | `DOUBLE PRECISION` | Not Null |
| `cache_optimized` | `BOOLEAN` | Not Null, Default `false` |
| `disconnect_aborted` | `BOOLEAN` | Not Null, Default `false` |
| `estimated_cost_usd` | `NUMERIC(12, 8)` | Not Null, Default `0` |
| `created_at` | `TIMESTAMPTZ` | Not Null, Indexed, Default `now()` |

#### Table: `cache_diagnostics`
| Column | Type | Constraints |
|---|---|---|
| `id` | `BIGSERIAL` | Primary Key |
| `request_log_id` | `BIGINT` | FK -> `request_logs.id`, Unique |
| `session_id` | `VARCHAR(128)` | Nullable, Indexed |
| `turn_index` | `INTEGER` | Not Null, Default `0` |
| `prefix_hash_256` | `CHAR(64)` | Nullable (SHA-256 of first 256 tokens) |
| `prefix_hash_512` | `CHAR(64)` | Nullable (SHA-256 of first 512 tokens) |
| `divergence_token_offset` | `INTEGER` | Nullable (first token index differing from turn N-1) |
| `wasted_prefill_tokens` | `INTEGER` | Not Null, Default `0` |
| `detected_patterns` | `JSONB` | Not Null, Default `'[]'` |
| `canonicalization_applied` | `JSONB` | Not Null, Default `'[]'` |
| `created_at` | `TIMESTAMPTZ` | Not Null, Default `now()` |

### 4.3 Cache Analyzer Diagnostic Rules
1. `LEADING_TIMESTAMP`: ISO-8601 dates, Unix timestamps, or relative clock strings found in the system prompt or first 256 tokens.
2. `VOLATILE_ID_IN_PREFIX`: UUIDs, trace IDs, or random hex tokens appearing in the system prompt or early message prefix.
3. `UNSORTED_TOOL_SCHEMA`: Tool/function parameter JSON keys are not canonically sorted or changed order compared to turn `N-1`.
4. `DYNAMIC_SYSTEM_MUTATION`: System prompt changed between turns `N-1` and `N` in the same session.
5. `PREFIX_RAG_INJECTION`: Newly inserted text appears *before* previously stable message content rather than appended after it.
6. `MID_HISTORY_MUTATION`: Earlier assistant or tool result messages were edited, truncated, or reformatted between turns.
7. `CHAT_TEMPLATE_WHITESPACE_DRIFT`: Trailing/leading whitespace differences in static blocks altering token boundaries.

### 4.4 Redis Keyspace Contract
* `rl:tb:{api_key_id}` (Hash: `tokens`, `last_refill_ms`) — Token bucket for TPM.
* `rl:rpm:{api_key_id}` (Hash: `tokens`, `last_refill_ms`) — Token bucket for RPM.
* `cache:sess:{api_key_id}:{session_id}` (JSON string, TTL 3600s) — Stores `{turn_index, block_size, token_ids_sample_or_hashes, tool_schema_fingerprint, system_hash}` for turn-over-turn diffing.
* `route:load:{upstream_id}` (Integer counter) — Active in-flight stream count for bounded-load consistent hashing (or in-process atomic counter per worker with optional Redis sync).

---

## 5. Phased Implementation Plan & Atomic Task Breakdown

Tasks within the same stage that do not list each other as dependencies can be executed concurrently.

---

### Stage 0: Foundation, Configuration & Contracts

#### Task `T0.1`: Project Scaffolding, Dependency Management & Settings
* **Dependencies:** None
* **Files:** `pyproject.toml`, `.env.example`, `app/__init__.py`, `app/config.py`, `app/main.py`
* **Requirements:**
  * Initialize `pyproject.toml` with Python `>=3.11`, dependencies (`fastapi`, `uvicorn[standard]`, `httpx`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `redis`, `pydantic-settings`, `tiktoken`, `tokenizers`, `prometheus-client`, `structlog`), and dev dependencies (`pytest`, `pytest-asyncio`, `respx`, `ruff`, `mypy`, `locust`).
  * Implement `Settings(BaseSettings)` in `app/config.py` covering database URL, Redis URL, admin key, upstream server list (URL, ID, weight, max_inflight, engine_type `vllm|llama_cpp|ollama|mock`), timeouts, circuit breaker thresholds, cache block size (default `16`), and pricing table per model.
  * Create minimal `app/main.py` FastAPI factory with placeholder lifespan hook.
* **Acceptance Criteria:** `pytest` runs cleanly; `Settings()` loads from `.env.example` without validation errors; `ruff check .` passes.

#### Task `T0.2`: Docker Compose Dev Stack & Controllable Mock Inference Server
* **Dependencies:** `T0.1`
* **Files:** `docker/docker-compose.yml`, `mock_upstream/server.py`, `mock_upstream/Dockerfile`
* **Requirements:**
  * Define Docker Compose services: `postgres:16-alpine` (with healthcheck), `redis:7-alpine` (with healthcheck), `prometheus`, and `mock-upstream`.
  * Build `mock_upstream/server.py` (standalone FastAPI app) implementing OpenAI `/v1/chat/completions` (streaming & non-streaming) and `/v1/models`.
  * Mock server must simulate:
    * Configurable TTFT delay and inter-token delay.
    * Simulated in-memory prefix cache (block size 16): computes matching prefix tokens against recent requests, reduces simulated TTFT on cache hits, and returns accurate `usage.prompt_tokens_details.cached_tokens`.
    * Fault injection via headers/query params (`X-Mock-Fail-Status`, `X-Mock-Hang-After-Chunks`).
    * Metric/endpoint `GET /mock/stats` reporting active in-flight generations and total cancelled generations (used to verify client disconnect propagation).
* **Acceptance Criteria:** `docker compose up -d` starts Postgres, Redis, and Mock Upstream cleanly; curling mock server streams valid OpenAI SSE chunks and increments cancelled count when `curl` is killed mid-stream.

#### Task `T0.3`: Shared Domain Schemas & Internal Contracts
* **Dependencies:** `T0.1`
* **Files:** `app/schemas/__init__.py`, `app/schemas/openai.py`, `app/schemas/admin.py`, `app/schemas/internal.py`
* **Requirements:**
  * Define strict Pydantic v2 models for OpenAI Chat Completions requests (allowing extra fields via `ConfigDict(extra="allow")` so engine-specific options pass through), usage payloads (`PromptTokensDetails` with `cached_tokens`), and SSE chunk structures.
  * Define internal dataclasses/Pydantic models: `UpstreamTarget`, `RateLimitResult`, `DetectedPattern`, `CacheAnalysisResult`, `CanonicalizationDiff`, `RequestTelemetry`.
  * Define admin API DTOs for key creation/listing, usage aggregates, and cache diagnostic reports.
* **Acceptance Criteria:** Unit tests validate round-trip serialization of OpenAI requests containing `tools`, `tool_calls`, and `stream_options` without dropping extra fields.

---

### Stage 1: Streaming Proxy & Disconnect Propagation

#### Task `T1.1`: Shared Async HTTP Client Pool & Lifespan Management
* **Dependencies:** `T0.1`, `T0.3`
* **Files:** `app/proxy/http_client.py`, `app/main.py`
* **Requirements:**
  * Implement an `UpstreamHTTPPool` managed inside FastAPI's `lifespan` context manager.
  * Configure `httpx.AsyncClient` with `httpx.Limits(max_connections=200, max_keepalive_connections=50)` and explicit `httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)`.
  * Ensure clean `await client.aclose()` on shutdown.
* **Acceptance Criteria:** Client pool is created once at startup, reused across requests, and properly closed on app shutdown.

#### Task `T1.2`: OpenAI-Compatible Proxy & Non-Buffering SSE Forwarder
* **Dependencies:** `T1.1`, `T0.3`
* **Files:** `app/proxy/sse.py`, `app/proxy/service.py`, `app/api/v1_proxy.py`
* **Requirements:**
  * Implement `POST /v1/chat/completions` and `GET /v1/models`.
  * For `stream=false`: forward JSON request, measure latency, return upstream status and JSON body.
  * For `stream=true`: inject `stream_options={"include_usage": True}` if not present, open `client.stream("POST", ...)`, yield raw SSE chunks immediately via `StreamingResponse(..., media_type="text/event-stream")` without buffering full output.
  * Set headers `Cache-Control: no-cache`, `Connection: keep-alive`, `X-Accel-Buffering: no`.
  * Parse SSE `data:` lines inline to capture first-token timestamp (TTFT) and final `usage` object while passing exact bytes downstream.
* **Acceptance Criteria:** Streaming responses emit tokens progressively with sub-5ms forwarding overhead; non-streaming responses match upstream JSON verbatim.

#### Task `T1.3`: Client Disconnect Detection & Upstream Cancellation
* **Dependencies:** `T1.2`
* **Files:** `app/proxy/service.py`, `app/proxy/sse.py`
* **Requirements:**
  * Wrap the upstream SSE async generator in a `try / except (asyncio.CancelledError, GeneratorExit) / finally` block that explicitly closes the `httpx` streaming response context (`await upstream_response.aclose()`).
  * Monitor Starlette `request.is_disconnected()` between chunk yields and race it against slow upstream reads (`asyncio.wait` with disconnect watcher task) so disconnects during a long prefill/TTFT stall immediately cancel the upstream HTTP request.
  * Flag `disconnect_aborted = True` in `RequestTelemetry`.
* **Acceptance Criteria:** Aborting a client connection mid-prefill or mid-stream terminates the upstream `httpx` request within 250 ms and increments the mock server's cancelled generation counter.

#### Task `T1.4`: Stage 1 Unit & Integration Test Suite
* **Dependencies:** `T0.2`, `T1.3`
* **Files:** `tests/conftest.py`, `tests/integration/test_proxy_streaming.py`
* **Requirements:**
  * Test streaming and non-streaming `/v1/chat/completions` against the mock server.
  * Test mid-stream client disconnect and prefill-stall disconnect; assert `GET /mock/stats` confirms `in_flight == 0` and `cancelled >= 1`.
  * Test upstream HTTP 4xx/5xx error passthrough formatting.
* **Acceptance Criteria:** All Stage 1 tests pass deterministically in CI without flakiness.

---

### Stage 2: Authentication, Persistence & Async Logging

#### Task `T2.1`: Async SQLAlchemy Engine, ORM Models & Alembic Migrations
* **Dependencies:** `T0.1`
* **Files:** `app/db/session.py`, `app/db/models.py`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial_schema.py`
* **Requirements:**
  * Configure `create_async_engine` with `asyncpg`, configurable `pool_size` and `max_overflow`, and `async_sessionmaker(expire_on_commit=False)`.
  * Implement ORM models matching Section 4.2 (`APIKey`, `RequestLog`, `CacheDiagnostic`) with composite indexes on `(api_key_id, created_at)` and `(session_id, created_at)`.
  * Configure async Alembic `env.py` and generate initial migration `0001_initial_schema.py` with full `upgrade()` and `downgrade()`.
* **Acceptance Criteria:** `alembic upgrade head`, `alembic downgrade base`, and `alembic upgrade head` succeed cleanly against Postgres 16.

#### Task `T2.2`: API Key Hashing, Auth Dependencies & Admin CRUD
* **Dependencies:** `T0.3`, `T2.1`
* **Files:** `app/auth/hashing.py`, `app/auth/dependency.py`, `app/db/repositories.py`, `app/api/admin.py`
* **Requirements:**
  * Generate keys with `secrets.token_urlsafe(32)` prefixed with `gw_live_`; hash with SHA-256 hex digest; compare using `hmac.compare_digest`.
  * Implement FastAPI auth dependencies:
    * `require_api_key`: validates Bearer token, rejects missing/invalid/revoked keys with `401 Unauthorized` in OpenAI error JSON format. Include a short TTL in-memory/Redis lookup cache (e.g., 30s) invalidated on revocation to keep auth off the DB hot path.
    * `require_admin_key`: validates `X-Admin-Key` header via constant-time comparison.
  * Implement `POST /admin/keys`, `GET /admin/keys`, and `DELETE /admin/keys/{key_id}`.
* **Acceptance Criteria:** Created keys authenticate `/v1/chat/completions`; revoked keys are rejected immediately; plaintext keys are never persisted in DB or logs.

#### Task `T2.3`: Off-Path Async Batched Telemetry Writer
* **Dependencies:** `T0.3`, `T2.1`
* **Files:** `app/db/batch_writer.py`, `app/main.py`
* **Requirements:**
  * Implement an `AsyncBatchWriter` backed by `asyncio.Queue(maxsize=10000)`.
  * Background consumer flushes records to PostgreSQL (`request_logs` and `cache_diagnostics`) in batches when either `batch_size >= 100` or `flush_interval >= 1.0s`.
  * Implement graceful flush on app shutdown so queued records are not dropped.
  * On DB transient error, log structured error and retry batch up to 3 times before dropping with a Prometheus dropped-records counter increment (never crash request path).
* **Acceptance Criteria:** Enqueueing logs adds `< 0.1 ms` to request latency; records persist accurately under burst traffic and during graceful shutdown.

#### Task `T2.4`: Stage 2 Integration Tests
* **Dependencies:** `T2.2`, `T2.3`
* **Files:** `tests/integration/test_auth_and_persistence.py`
* **Requirements:**
  * Test full key lifecycle (create -> authorize -> log request -> revoke -> 401).
  * Verify `request_logs` rows are persisted asynchronously with accurate status codes, latencies, and foreign keys.
  * Verify invalid admin keys return `401`/`403`.
* **Acceptance Criteria:** All auth, migration, and batch persistence tests pass against live Postgres.

---

### Stage 3: Atomic Rate Limiting & Streamed Token Accounting

#### Task `T3.1`: Redis Client & Atomic Lua Token-Bucket Scripts
* **Dependencies:** `T0.1`, `T0.3`
* **Files:** `app/ratelimit/redis_client.py`, `app/ratelimit/lua_scripts.py`, `app/ratelimit/limiter.py`
* **Requirements:**
  * Configure shared `redis.asyncio.Redis` connection pool in app lifespan.
  * Author and preload (via `SCRIPT LOAD` / `EVALSHA`) two atomic Lua scripts:
    1. `RESERVE_SCRIPT`: Uses Redis server time (`TIME`) to refill both RPM and TPM token buckets cleanly, checks if `rpm_tokens >= 1` and `tpm_tokens >= estimated_tokens`, atomically deducts if allowed, and returns `{allowed, remaining_tokens, retry_after_sec, reset_epoch}`.
    2. `RECONCILE_SCRIPT`: Adjusts the TPM bucket by `delta = estimated_tokens - actual_tokens` (refunding unused reserved tokens capped at `burst_tokens`, or deducting extra tokens if actual exceeded estimate, allowing brief negative debt rather than dropping mid-stream).
  * Configurable fail-open vs. fail-closed behavior if Redis is unreachable (`RATE_LIMIT_FAIL_OPEN`, default `false` in production).
* **Acceptance Criteria:** Lua scripts execute atomically in a single Redis round trip; zero race conditions under parallel coroutine execution.

#### Task `T3.2`: Streamed Token Accounting & Disconnect Fallback Estimator
* **Dependencies:** `T0.3`, `T1.2`
* **Files:** `app/ratelimit/token_counter.py`
* **Requirements:**
  * Compute pre-request reservation: `prompt_tokens` (via tokenizer) + `min(request.max_tokens or default_reserve, max_reserve_cap)`.
  * Extract exact `prompt_tokens`, `completion_tokens`, and `prompt_tokens_details.cached_tokens` from final SSE usage chunk or non-streaming JSON body.
  * Fallback estimator: if the client disconnects mid-stream or the upstream omits `usage`, accumulate streamed `delta.content` and `delta.tool_calls` text fragments and compute completion tokens via local tokenizer so quotas cannot be bypassed by disconnecting before `[DONE]`.
* **Acceptance Criteria:** Exact usage matches upstream when completed; early disconnects still deduct accurate generated token counts.

#### Task `T3.3`: Rate-Limit Integration & Response Headers
* **Dependencies:** `T1.2`, `T2.2`, `T3.1`, `T3.2`
* **Files:** `app/proxy/service.py`, `app/api/v1_proxy.py`
* **Requirements:**
  * Wire Phase 1 (`reserve`) before upstream dispatch and Phase 2 (`reconcile`) inside the `finally` block of both streaming and non-streaming flows.
  * Return `429 Too Many Requests` with OpenAI-formatted error JSON and `Retry-After`, `X-RateLimit-Remaining-Tokens`, and `X-RateLimit-Reset` headers when denied.
  * Attach rate-limit headers to all successful responses.
* **Acceptance Criteria:** Exhausted keys receive `429` with accurate `Retry-After`; tokens refill at configured TPM/RPM rate; unused reserved tokens are refunded after short completions.

#### Task `T3.4`: Concurrency & Race-Condition Test Suite
* **Dependencies:** `T3.3`
* **Files:** `tests/stress/test_rate_limit_concurrency.py`
* **Requirements:**
  * Spawn 100 concurrent `asyncio.gather` requests sharing a single API key with `burst_tokens` and `rpm` sufficient for exactly 20 requests.
  * Assert strictly `<= 20` succeed (`200`) and strictly `>= 80` fail (`429`) with zero overruns.
  * Test mid-stream disconnect token accounting to ensure repeated early disconnects deplete the TPM bucket.
* **Acceptance Criteria:** Zero quota leaks across 10 consecutive runs.

---

### Stage 4: Reliability & Upstream Resilience

#### Task `T4.1`: Granular Timeouts & Pre-First-Byte Retry Policy
* **Dependencies:** `T1.1`, `T1.2`
* **Files:** `app/reliability/retry.py`, `app/proxy/service.py`
* **Requirements:**
  * Enforce separate `connect`, `read` (inter-chunk stall timeout), `write`, and `pool` timeouts via `httpx.Timeout`.
  * Implement bounded retry helper (max 2 retries by default) with full-jitter exponential backoff (`base=0.1s, cap=2.0s`).
  * Retry **only** on `ConnectError`, `ConnectTimeout`, `ReadTimeout` before first byte, or HTTP `502`/`503`/`504`.
  * **Strict invariant:** Never retry once the first SSE chunk has been yielded to the client; emit a clean SSE error frame or close the stream and mark telemetry accordingly.
  * Exclude the failed upstream ID when selecting a fallback upstream on retry.
* **Acceptance Criteria:** Upstream 503 on attempt 1 transparently succeeds on healthy fallback upstream; mid-stream upstream crash never duplicates partial text.

#### Task `T4.2`: Per-Upstream Circuit Breaker & Active Health Checker
* **Dependencies:** `T0.1`, `T1.1`
* **Files:** `app/reliability/circuit_breaker.py`, `app/reliability/health_checker.py`, `app/main.py`
* **Requirements:**
  * Implement a per-upstream state machine (`CLOSED` -> `OPEN` -> `HALF_OPEN`):
    * Rolling window failure tracking (e.g., open if >= 5 consecutive failures or >= 50% error rate over last 20 requests).
    * Cooldown period (`open_timeout_sec`, default 15s) before transitioning to `HALF_OPEN`.
    * Allow 1 probe request in `HALF_OPEN`; close on success, re-open on failure.
  * Implement background `HealthChecker` polling each upstream's `/health` or `/v1/models` every `10s` to maintain upstream readiness state.
* **Acceptance Criteria:** Failing upstream trips to `OPEN` and stops receiving traffic; recovers automatically via `HALF_OPEN` when upstream heals.

#### Task `T4.3`: Graceful Shutdown & Active SSE Stream Draining
* **Dependencies:** `T1.2`, `T2.3`
* **Files:** `app/reliability/shutdown.py`, `app/main.py`, `app/api/health.py`
* **Requirements:**
  * Track active in-flight streams with an async counter and `asyncio.Event`.
  * On `SIGTERM` / lifespan shutdown:
    1. Mark readiness probe (`/health/ready`) as `503` so load balancers stop sending new traffic.
    2. Reject new `/v1/chat/completions` requests with `503 Service Unavailable`.
    3. Wait up to `SHUTDOWN_DRAIN_TIMEOUT_SEC` (default 30s) for active SSE streams to finish cleanly.
    4. Flush `AsyncBatchWriter` to PostgreSQL, close `httpx` and Redis pools, and dispose SQLAlchemy engine.
* **Acceptance Criteria:** Sending `SIGTERM` during an active 3-second SSE stream lets the stream complete and flushes its DB log before process exit.

#### Task `T4.4`: Fault-Injection & Resilience Tests
* **Dependencies:** `T0.2`, `T4.1`, `T4.2`, `T4.3`
* **Files:** `tests/integration/test_reliability.py`
* **Requirements:**
  * Test failover across 2 mock upstreams when upstream 1 returns `503` or stalls before first byte.
  * Test circuit breaker state transitions (`CLOSED` -> `OPEN` -> `HALF_OPEN` -> `CLOSED`).
  * Test mid-stream upstream stall triggers read timeout without retrying.
  * Test graceful drain during active stream.
* **Acceptance Criteria:** All fault scenarios pass deterministically with exact failure/retry/success accounting.

---

### Stage 5: Agent-Aware Cache Analyzer, Auto-Canonicalization & Prefix-Aware Routing

#### Task `T5.1`: Prompt Serializer, Tokenizer Adapter & Block-Aligned Prefix Hasher
* **Dependencies:** `T0.1`, `T0.3`
* **Files:** `app/cache_analyzer/tokenizer.py`
* **Requirements:**
  * Implement a deterministic prompt renderer that serializes `messages` and `tools` into a canonical string/token stream approximating target chat templates (with pluggable support for HuggingFace tokenizer `apply_chat_template` when configured, and deterministic OpenAI ChatML-style serialization + `tiktoken` fallback).
  * Compute block-aligned SHA-256 prefix hashes (default `block_size = 16` tokens matching vLLM APC) plus rolling milestone hashes: `prefix_hash_256` (first 256 tokens) and `prefix_hash_512` (first 512 tokens).
  * Cache loaded tokenizer instances in memory so tokenization takes `< 1 ms` for typical prompts.
* **Acceptance Criteria:** Identical prompts produce identical token arrays and block hashes; changing 1 character in token 5 changes every block hash from block 0 onward while preserving token length accuracy.

#### Task `T5.2`: Static Pattern Detector & Turn-over-Turn Trajectory Diffing Engine
* **Dependencies:** `T3.1`, `T5.1`
* **Files:** `app/cache_analyzer/patterns.py`, `app/cache_analyzer/diff_engine.py`
* **Requirements:**
  * Implement static pattern detectors for all 7 rules in Section 4.3 (`LEADING_TIMESTAMP`, `VOLATILE_ID_IN_PREFIX`, `UNSORTED_TOOL_SCHEMA`, `DYNAMIC_SYSTEM_MUTATION`, `PREFIX_RAG_INJECTION`, `MID_HISTORY_MUTATION`, `CHAT_TEMPLATE_WHITESPACE_DRIFT`), each returning `{rule_id, severity, location, suggestion}`.
  * Implement Redis-backed rolling session tracker (`cache:sess:{api_key_id}:{session_id}`, TTL 3600s):
    * Compare current turn `N` token IDs against stored turn `N-1` token IDs to find the exact `divergence_token_offset`.
    * Compute `estimated_cached_tokens = (divergence_token_offset // block_size) * block_size` (for turns `N > 0` where divergence >= minimum cacheable block).
    * Compute `wasted_prefill_tokens`: tokens from previous turn that *could* have been reused if divergence had not occurred early (`max(0, prev_prompt_tokens - estimated_cached_tokens)` when a prefix mutation rule fired).
  * Reconcile `estimated_cached_tokens` with upstream-reported `engine_cached_tokens` post-response to log estimator accuracy.
* **Acceptance Criteria:** Multi-turn synthetic agent traces (clean append vs. leading timestamp vs. reordered tools vs. mutated tool output) report exact divergence token offsets and trigger the expected diagnostic rule IDs.

#### Task `T5.3`: Opt-In Auto-Canonicalization Middleware (`X-Cache-Optimize: true`)
* **Dependencies:** `T5.1`, `T5.2`
* **Files:** `app/cache_analyzer/canonicalizer.py`, `app/proxy/service.py`
* **Requirements:**
  * When `X-Cache-Optimize: true` is passed by the client:
    1. Recursively sort JSON keys in `tools` / `functions` definitions and sort tool arrays deterministically by tool `name`.
    2. Detect volatile timestamp/request-ID lines inside the `system` message; hoist them out of the static system prefix into an appended volatile metadata block at the end of the latest `user` message (preserving semantic context without breaking the static system KV prefix).
    3. Normalize redundant whitespace inside system/tool blocks.
  * Return a `CanonicalizationDiff` recording every transform applied; attach `X-Cache-Optimized: true` response header and store applied transforms in `cache_diagnostics.canonicalization_applied`.
  * When targeting `vllm` upstreams with tenant isolation enabled, inject `cache_salt = sha256(api_key_id)[:16]` into the upstream request body.
* **Acceptance Criteria:** Turning on `X-Cache-Optimize: true` converts a prompt with shuffled tools and leading timestamps into identical prefix hashes across consecutive turns while preserving all tool semantics and user instructions.

#### Task `T5.4`: Bounded-Load Consistent Hashing Upstream Router
* **Dependencies:** `T4.2`, `T5.1`
* **Files:** `app/cache_analyzer/router.py`, `app/proxy/service.py`
* **Requirements:**
  * Implement a consistent hash ring (with virtual nodes, e.g., 150 vnodes per upstream) keyed on `prefix_hash_512` (falling back to `prefix_hash_256` or `session_id` for short prompts).
  * Enforce a **bounded load cap** per upstream (`max_load = ceil(total_inflight / healthy_count * load_factor)` with configurable `load_factor = 1.25` and hard per-worker `max_inflight`): if the primary ring node exceeds its cap or has an `OPEN` circuit breaker, walk clockwise to the next eligible healthy upstream.
  * Track in-flight counts per upstream using `try / finally` so disconnects always decrement load.
* **Acceptance Criteria:** Requests sharing a 512-token prefix consistently land on the same upstream when under load cap; heavy burst on one prefix spills cleanly to secondary upstreams without overloading worker 1.

#### Task `T5.5`: Usage & Cache Diagnostics Reporting API
* **Dependencies:** `T2.2`, `T2.3`, `T5.2`
* **Files:** `app/db/repositories.py`, `app/api/admin.py`
* **Requirements:**
  * Implement `GET /admin/usage`: aggregated token counts, estimated vs. engine cached tokens, cache hit ratio, cost savings estimate (using configurable uncached vs. cached token pricing), and latency percentiles (`percentile_cont` in PostgreSQL).
  * Implement `GET /admin/cache-reports`:
    * Top cache-busting patterns ranked by frequency and total `wasted_prefill_tokens`.
    * Session trajectory timeline (`GET /admin/cache-reports/sessions/{session_id}`) showing turn-by-turn prompt tokens, divergence offset, cached tokens, TTFT, and detected rules.
    * Before-vs-after optimization summary comparing `cache_optimized=false` vs `cache_optimized=true` hit rates and mean/p95 TTFT.
* **Acceptance Criteria:** Endpoints return accurate SQL aggregations and execute in `< 100 ms` on 10,000+ logged requests.

#### Task `T5.6`: Cache Analyzer & Routing Test Suite
* **Dependencies:** `T5.2`, `T5.3`, `T5.4`, `T5.5`
* **Files:** `tests/unit/test_cache_analyzer.py`, `tests/unit/test_consistent_router.py`, `tests/integration/test_cache_optimization_e2e.py`
* **Requirements:**
  * Unit tests for all 7 pattern detectors, canonicalizer idempotency, and bounded-load ring redistribution under hotspot load and node failure.
  * End-to-end integration test running a 5-turn simulated agent conversation against the mock upstream (with simulated APC) twice—once raw (`X-Cache-Optimize: false`) and once optimized (`X-Cache-Optimize: true`)—asserting higher `engine_cached_tokens` and lower TTFT when optimized.
* **Acceptance Criteria:** Full Stage 5 test suite passes; E2E test proves measurable cache-hit and TTFT improvement.

---

### Stage 6: Observability, Load Testing, Benchmarking & Deployment

#### Task `T6.1`: Structured JSON Logging & Request Correlation
* **Dependencies:** `T0.1`, `T1.2`
* **Files:** `app/observability/logging.py`, `app/main.py`
* **Requirements:**
  * Configure `structlog` to emit JSON logs in production and readable colored logs in local dev.
  * Bind `request_id`, `api_key_prefix`, `session_id`, and `upstream_id` via `contextvars` middleware so every log line across proxy, rate limiter, circuit breaker, and cache analyzer includes full trace context.
  * Ensure raw API keys and sensitive prompt bodies are never logged at `INFO` level.
* **Acceptance Criteria:** Every request emits structured JSON logs with consistent `request_id` across all modules and zero leaked secrets.

#### Task `T6.2`: Prometheus Metrics & Health Probes
* **Dependencies:** `T2.1`, `T3.1`, `T4.2`, `T5.2`
* **Files:** `app/observability/metrics.py`, `app/api/health.py`, `docker/prometheus.yml`
* **Requirements:**
  * Expose `/metrics` with the following metrics:
    * `gateway_requests_total` (Counter: `model`, `upstream_id`, `status_code`, `stream`)
    * `gateway_tokens_total` (Counter: `model`, `type=prompt|completion|estimated_cached|engine_cached`)
    * `gateway_ttft_seconds` (Histogram: `model`, `upstream_id`, `cache_optimized`)
    * `gateway_overhead_seconds` (Histogram: `stream`)
    * `gateway_cache_patterns_total` (Counter: `pattern_id`)
    * `gateway_wasted_prefill_tokens_total` (Counter: `pattern_id`)
    * `gateway_ratelimit_rejections_total` (Counter: `reason=rpm|tpm`)
    * `gateway_upstream_circuit_state` (Gauge: `upstream_id`, `0=closed, 1=open, 2=half_open`)
    * `gateway_inflight_streams` (Gauge: `upstream_id`)
    * `gateway_client_disconnects_total` (Counter: `upstream_id`)
    * `gateway_log_batch_dropped_total` (Counter)
  * Implement `/health/live` and `/health/ready` checking Postgres (`SELECT 1`), Redis (`PING`), and active upstream count.
* **Acceptance Criteria:** Prometheus successfully scrapes `/metrics`; `/health/ready` returns `503` if Redis or Postgres stops or all circuits open.

#### Task `T6.3`: Locust Load Testing & vLLM / llama.cpp Benchmark Harness
* **Dependencies:** `T5.6`, `T6.2`
* **Files:** `loadtests/locustfile.py`, `loadtests/benchmark_vllm.py`, `loadtests/README.md`
* **Requirements:**
  * Build Locust scenarios:
    1. **Gateway Overhead:** High-concurrency streaming against low-latency mock upstream; records p50/p95/p99 added latency and throughput (RPS) at concurrency 10, 50, 100.
    2. **Rate Limit Enforcement:** Burst above configured quota and verify exact 429 enforcement.
    3. **Disconnect Chaos:** Randomly abort 20% of active streams after 3 chunks and verify zero leaked slots.
    4. **Upstream Failover:** Trigger intermittent 503s on one upstream and log retry success vs. failure counts.
  * Build `loadtests/benchmark_vllm.py`: runs realistic 10-turn coding/tool-use agent trajectories (2,000–6,000 token prompts with timestamps and shuffled tool schemas) against `llama-server` (`--cram`) locally or `vLLM` (`--enable-prefix-caching`) on Colab/Kaggle GPU; outputs Markdown summary table comparing unoptimized vs. `X-Cache-Optimize: true` (hit rate, cached tokens, p50/p99 TTFT, estimated cost).
* **Acceptance Criteria:** Both Locust headless run and benchmark script produce reproducible JSON + Markdown reports ready for README publication.

#### Task `T6.4`: Multi-Stage Dockerfile, GitHub Actions CI & Deployment Config
* **Dependencies:** `T2.1`, `T6.2`
* **Files:** `docker/Dockerfile`, `.github/workflows/ci.yml`, `README.md`
* **Requirements:**
  * Create multi-stage `docker/Dockerfile` (builder stage installing wheels -> slim non-root runtime image with `uvicorn`).
  * Create GitHub Actions workflow `.github/workflows/ci.yml` with Postgres 16 and Redis 7 service containers running:
    * `ruff check` and `mypy`
    * `alembic upgrade head`
    * `pytest tests/unit tests/integration tests/stress`
    * Docker image build check
  * Provide deployment configuration (`render.yaml` or `fly.toml` / Railway config) pointing the live demo at the controllable mock/CPU backend or recorded benchmark dataset with clear demo labels.
* **Acceptance Criteria:** CI pipeline turns green on push; Docker image builds under 250 MB and boots cleanly against Compose stack.

---

### Stage 7: Analytics & Cache Diagnostics Dashboard (Optional)

#### Task `T7.1`: React + Vite + TypeScript App Shell & Typed API Client
* **Dependencies:** `T4.1`, `T5.5`
* **Files:** `dashboard/package.json`, `dashboard/src/api/client.ts`, `dashboard/src/App.tsx`, `app/main.py` (CORS config)
* **Requirements:**
  * Initialize Vite + React + TypeScript + Tailwind CSS project.
  * Configure CORS in FastAPI (`CORS_ORIGINS` setting) for dashboard origin.
  * Build typed API client handling `X-Admin-Key` header storage (session-only) and polling hooks for `/admin/keys`, `/admin/usage`, and `/admin/cache-reports`.
* **Acceptance Criteria:** `npm run build` succeeds with zero TypeScript errors; dashboard connects cleanly to local FastAPI instance.

#### Task `T7.2`: API Key Management & Usage Metrics Views
* **Dependencies:** `T7.1`
* **Files:** `dashboard/src/pages/KeysPage.tsx`, `dashboard/src/pages/UsagePage.tsx`
* **Requirements:**
  * Keys view: table of API keys with TPM/RPM/burst limits, status badges, create-key modal displaying generated secret once with copy button, and revoke button.
  * Usage view: KPI cards (total requests, total tokens, cache hit %, estimated cost savings, p50/p99 TTFT) and time-series charts using Recharts.
* **Acceptance Criteria:** Admin can create/revoke keys and inspect live usage updates directly from the UI.

#### Task `T7.3`: Cache Diagnostics & Turn-over-Turn Diff Visualizer
* **Dependencies:** `T7.1`, `T5.5`
* **Files:** `dashboard/src/pages/CacheReportsPage.tsx`, `dashboard/src/components/PrefixDiffBar.tsx`
* **Requirements:**
  * Display top cache-busting patterns ranked by wasted prefill tokens alongside actionable fix suggestions.
  * Render a before-vs-after comparison panel (`Raw` vs `X-Cache-Optimize: true`) correlating cache hit rate with TTFT reduction.
  * Render a session drill-down timeline with `PrefixDiffBar` showing cached prefix blocks (green) vs. divergence point & recomputed suffix (red) per turn.
* **Acceptance Criteria:** Selecting a multi-turn session clearly highlights the exact turn and token offset where prefix caching broke and shows recovery once canonicalization is enabled.

---

## 6. Verification & Benchmark Publishing Checklist

Before considering the project release-ready, execute and record results for these 4 publishable proofs:
1. **Gateway Overhead Benchmark:** Direct upstream vs. through-gateway p50/p95/p99 latency and RPS at 10, 50, and 100 concurrent streaming users.
2. **Cache Diagnostics & Optimization Benchmark (vLLM APC on GPU):** 10-turn agent workload with realistic cache-busters (timestamps + unsorted tool schemas) comparing baseline vs. `X-Cache-Optimize: true` on cached tokens, hit ratio, TTFT, and modeled API cost.
3. **Concurrency & Quota Proof:** Output of `test_rate_limit_concurrency.py` demonstrating 0% quota overrun under 100 parallel requests and accurate mid-stream disconnect token accounting.
4. **Resilience & Slot-Release Proof:** Upstream failover metrics during simulated 503 storms and proof that client disconnects release upstream GPU/mock slots in `< 250 ms`.