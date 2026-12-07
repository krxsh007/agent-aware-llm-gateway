# Load Testing & Prefix-Cache Benchmarks

## 1. Locust Load Test (Streaming Overhead, Rate Limits, Disconnect Chaos, Failover)

```bash
export GATEWAY_API_KEY="gw_live_..."
locust -f loadtests/locustfile.py \
  --headless \
  --host http://localhost:8000 \
  --users 50 \
  --spawn-rate 10 \
  --run-time 30s
```

To target a single scenario class (e.g. `GatewayOverheadUser` at 100 concurrent users):

```bash
locust -f loadtests/locustfile.py GatewayOverheadUser \
  --headless --host http://localhost:8000 -u 100 -r 20 -t 30s
```

## 2. 10-Turn Agent Prefix-Cache Benchmark (`vLLM` APC / `llama-server` / Mock)

```bash
python loadtests/benchmark_vllm.py \
  --url http://localhost:8000 \
  --api-key "gw_live_..." \
  --model "mock-gpt-4o" \
  --turns 10 \
  --json-out benchmark_results.json
```
