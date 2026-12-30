# Metrics and dashboards

The status profile runs Prometheus, Grafana, node-exporter and a small GPU
collector alongside the model services. The model services expose their own
metrics where the upstream server supports it.

| Service | Port | What it provides |
|---|---|---|
| Prometheus | `:9199` | Metrics storage and queries, 30 day retention |
| Grafana | `:9200` | SparkStack dashboard and ad hoc queries |
| node-exporter | internal `:9100` | Host CPU, memory, disk and network |
| spark-cu (chat) | internal `spark-cu:8000/metrics` | Chat requests, tokens, KV/prefix cache, decode/prefill rate, MTP acceptance (also exports key `vllm:*` aliases) |
| llama.cpp | internal `:8080/metrics` | Embedding and reranking throughput and queue |
| GPU collector | textfile | GPU utilization, power, temperature and SM clock |

Grafana has anonymous viewer access on the LAN. The admin user is `admin`; the
password comes from `GRAFANA_ADMIN_PASSWORD` in `.env` (generated automatically
with the other stack secrets, applied on Grafana's first startup). Restrict
network access before exposing the box beyond a trusted network.

## Quick start

```bash
./sparkstack.sh up status
```

Open <http://spark:9200> and choose the **SparkStack** dashboard. Prometheus is at <http://spark:9199>.

The dashboard is organized in four bands:

- **Overview**: serving status, live decode/prefill tok/s, running slots, queue,
  RAM available.
- **KPI strip**: KV cache occupancy, cumulative prefix reuse, MTP acceptance,
  TTFT p95, request rate, and failure rate.
- **Throughput & latency**: token throughput, request outcomes by
  `finish_reason`, TTFT/end-to-end percentiles, and prefill/decode/queue times.
- **Engine & cache**: KV pool occupancy vs prefix snapshots, prefix reuse,
  MTP acceptance and accepted/proposed draft rates, plus memory, GPU
  utilization, GPU temperature, GPU power/clock.

All panels are backed by spark.cu's native `spark_cu_*` counters/histograms and
the exported `vllm:*` compatibility aliases; raw series stay queryable in
Prometheus for ad hoc analysis.

## GPU collector

The status profile runs a small CUDA container that calls `nvidia-smi` every 15 seconds and writes the supported fields to node-exporter's textfile collector. No host setup is needed.

The sample file is `data/node-exporter/textfile/gpu.prom`. The `GPU sample age` panel should stay under 30 seconds. If it grows, check `docker logs sparkstack-gpu-exporter-1` and confirm the container is healthy.

## What GB10 reports

These fields work and are collected:

- GPU utilization
- GPU temperature
- Board power draw
- SM clock

These do not work on GB10 in the usual way:

- Framebuffer used and free: there is no separate framebuffer. Use system memory and spark.cu's KV/prefix-cache metrics instead.
- DCGM profiling metrics: the profiling module is not loaded on this hardware.
- Memory copy utilization: the copy engine metric reads zero.

Chat memory pressure is visible in `spark_cu_kv_pool_used_tokens` /
`spark_cu_kv_pool_total_tokens`, `spark_cu_prefix_cache_entries`, and
`spark_cu_waiting_requests`. Unified memory is reported by node-exporter.
Prometheus scrapes `http://spark-cu:8000/metrics` over the private compose
network (no bearer token needed). Exported compatibility series include
`vllm:num_requests_running`, `vllm:num_requests_waiting`,
`vllm:generation_tokens_total`, `vllm:prompt_tokens_total` and
`vllm:spec_decode_draft_acceptance_rate`.

## Useful queries

```promql
up{job="spark-cu"}
rate(vllm:generation_tokens_total{job="spark-cu"}[1m])
spark_cu_decode_tokens_per_second{job="spark-cu"}
spark_cu_prefill_tokens_per_second{job="spark-cu"}
spark_cu_avg_decode_tokens_per_second{job="spark-cu"}
spark_cu_prompt_tokens_total{job="spark-cu"}
spark_cu_cached_prefix_tokens_total{job="spark-cu"}
spark_cu_kv_pool_used_tokens{job="spark-cu"}
spark_cu_kv_pool_total_tokens{job="spark-cu"}
vllm:num_requests_running{job="spark-cu"}
vllm:num_requests_waiting{job="spark-cu"}
spark_cu_mtp_acceptance_rate{job="spark-cu"}
spark_cu_requests_total{job="spark-cu"}
spark_cu_requests_by_finish_reason{job="spark-cu"}
histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{job="spark-cu"}[5m])))
histogram_quantile(0.95, sum by (le) (rate(vllm:e2e_request_latency_seconds_bucket{job="spark-cu"}[5m])))
histogram_quantile(0.95, sum by (le) (rate(spark_cu_request_prefill_time_seconds_bucket{job="spark-cu"}[5m])))
node_memory_MemAvailable_bytes
```

Prometheus keeps 30 days in the `prometheus_data` Docker volume. Grafana state lives in `grafana_data`. After editing `config/prometheus/prometheus.yml`, run `./sparkstack.sh reload` (or restart the container) so Prometheus loads the new scrape config.

## Troubleshooting

- A target is down: the matching profile is not running. `./sparkstack.sh up` starts the ship set; start `vision` separately when needed.
- GPU panels are empty: check `docker logs sparkstack-gpu-exporter-1` and `cat data/node-exporter/textfile/gpu.prom`.
- GPU sample age keeps growing: the exporter container is unhealthy. Restart it with `docker compose --profile status restart gpu-exporter`.
- Grafana shows no dashboard: check the container logs and the provisioning paths under `config/grafana`.
- Prometheus restarts with a permission error: use the named volumes in Compose, not a host bind mount for `/prometheus`.
- Host memory looks full: this is shared with the GPU. Compare `node_memory_MemAvailable_bytes` with the ship-set budget in [models.md](models.md).

Metrics are for a trusted LAN. Prometheus has no authentication and Grafana allows anonymous viewing.
