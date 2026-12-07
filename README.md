# Agent-Aware LLM Gateway

An OpenAI-compatible, production-oriented LLM gateway built with FastAPI, PostgreSQL 16, and Redis 7. Beyond core proxy infrastructure (non-buffering SSE streaming, instant client disconnect propagation, SHA-256 API key auth, atomic Redis Lua rate limiting, circuit breakers, and graceful drain), it provides **real-time KV prefix-cache diagnostics**, **turn-over-turn trajectory diffing**, **opt-in prompt canonicalization (`X-Cache-Optimize: true`)**, and **bounded-load consistent prefix routing**.

## Key Capabilities

- **Non-Buffering SSE & Disconnect Cancellation:** Forwards OpenAI SSE chunks with sub-5 ms overhead and aborts stalled upstream prefill/generation streams within 250 ms when the client disconnects.
- **Exact Prefix-Cache Diagnostics:** Renders and tokenizes requests (`tiktoken` + `tokenizers`/`jinja2`), computes chained block hashes, diffs turn `N` vs turn `N-1` in Redis to find exact `±0` token divergence, and flags 7 cache-busting patterns (`LEADING_TIMESTAMP`, `VOLATILE_ID_IN_PREFIX`, `UNSORTED_TOOL_SCHEMA`, `DYNAMIC_SYSTEM_MUTATION`, `PREFIX_RAG_INJECTION`, `MID_HISTORY_MUTATION`, `CHAT_TEMPLATE_WHITESPACE_DRIFT`).
- **Opt-In Auto-Canonicalization (`X-Cache-Optimize: true`):** Recursively sorts tool JSON schema keys and tool lists, normalizes whitespace, and hoists volatile timestamps/IDs from static system prompts to the trailing message—plus injects `cache_salt` for vLLM tenant isolation.
- **Bounded-Load Consistent Routing:** Routes requests sharing `prefix_hash_512` / `prefix_hash_256` to sticky upstreams while spilling hotspots cleanly when load exceeds `load_factor`.
- **Atomic Two-Phase Rate Limiting:** Redis Lua scripts atomically reserve RPM + estimated TPM pre-request and reconcile actual/disconnect-estimated tokens post-stream.
- **Resilience & Observability:** Pre-first-byte retries on healthy fallback upstreams, Closed/Open/Half-Open circuit breakers, graceful stream draining, `structlog` JSON correlation, and Prometheus `/metrics`.

## Quickstart

```bash
# 1. Start backing services (Postgres 16, Redis 7, Prometheus, Mock Upstream)
docker compose -f docker/docker-compose.yml up -d

# 2. Install & configure
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

# 3. Apply database migrations & run gateway
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000

# 4. (Optional) Start the Analytics & Cache Diagnostics Dashboard
cd dashboard && npm install && npm run dev
```

## API Usage Example

```bash
# Create an API key
curl -s -X POST http://localhost:8000/admin/keys \
  -H "X-Admin-Key: gw_admin_dev_secret_change_me" \
  -H "Content-Type: application/json" \
  -d '{"name":"coding-agent","rate_limit_tpm":200000,"rate_limit_rpm":120,"burst_tokens":200000}'

# Send a multi-turn request with cache diagnostics + auto-canonicalization
curl -N http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw_live_..." \
  -H "X-Session-ID: agent-run-42" \
  -H "X-Cache-Optimize: true" \
  -H "Content-Type: application/json" \
  -d '{"model":"mock-gpt-4o","stream":true,"messages":[{"role":"system","content":"Current time: 2026-12-07T12:00:00Z\nYou are a helper."},{"role":"user","content":"Hello"}]}'
```

## Testing & Benchmarks

```bash
ruff check app mock_upstream alembic tests loadtests
mypy app mock_upstream
pytest tests/unit tests/integration tests/stress -v
```

See [loadtests/README.md](loadtests/README.md) for Locust load tests and the 10-turn `benchmark_vllm.py` harness.
