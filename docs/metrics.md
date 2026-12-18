# Metrics and dashboards

The status profile runs Prometheus, Grafana, node-exporter and a small GPU
collector alongside the model services. The model services expose their own
metrics where the upstream server supports it.

| Service | Port | What it provides |
|---|---|---|
| Prometheus | `:9199` | Metrics storage and queries, 30 day retention |
| Grafana | `:9200` | SparkStack dashboard and ad hoc queries |
| node-exporter | internal `:9100` | Host CPU, memory, disk and network |
| AEON4 (chat, vLLM) | internal `aeon4:8000/metrics` | Chat requests, tokens, KV/prefix cache, speculative decoding |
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

The dashboard is one glance: a status strip (serving, decode/prefill tok/s,
requests waiting, RAM available), then three trends — chat throughput, memory
against the 10 GiB watchdog line, and GPU utilization. Deeper vLLM series
(`vllm:num_requests_running`, `vllm:kv_cache_usage_perc`,
`vllm:prefix_cache_hits_total`, `vllm:spec_decode_num_accepted_tokens_total`)
stay in Prometheus for ad hoc queries.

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

- Framebuffer used and free: there is no separate framebuffer. Use system memory and vLLM's KV/prefix-cache metrics instead.
- DCGM profiling metrics: the profiling module is not loaded on this hardware.
- Memory copy utilization: the copy engine metric reads zero.

Chat memory pressure is visible in vLLM's `vllm:kv_cache_usage_perc`,
`vllm:num_requests_waiting` and `vllm:num_preemptions_total` metrics. Unified
memory is reported by node-exporter. Prometheus scrapes
`http://aeon4:8000/metrics` over the private compose network (no bearer token
needed).

## Useful queries

```promql
up{job="aeon4"}
rate(vllm:generation_tokens_total{job="aeon4"}[1m])
rate(vllm:prompt_tokens_by_source_total{job="aeon4",source="local_compute"}[1m])
rate(vllm:prompt_tokens_by_source_total{job="aeon4",source="local_cache_hit"}[1m])
vllm:num_requests_running{job="aeon4"}
vllm:num_requests_waiting{job="aeon4"}
vllm:kv_cache_usage_perc{job="aeon4"}
rate(vllm:spec_decode_num_accepted_tokens_total{job="aeon4"}[5m])
  / rate(vllm:spec_decode_num_draft_tokens_total{job="aeon4"}[5m])
node_memory_MemAvailable_bytes
```

Prometheus keeps 30 days in the `prometheus_data` Docker volume. Grafana state lives in `grafana_data`.

## Troubleshooting

- A target is down: the matching profile is not running. `./sparkstack.sh up` starts the ship set; start `vision` separately when needed.
- GPU panels are empty: check `docker logs sparkstack-gpu-exporter-1` and `cat data/node-exporter/textfile/gpu.prom`.
- GPU sample age keeps growing: the exporter container is unhealthy. Restart it with `docker compose --profile status restart gpu-exporter`.
- Grafana shows no dashboard: check the container logs and the provisioning paths under `config/grafana`.
- Prometheus restarts with a permission error: use the named volumes in Compose, not a host bind mount for `/prometheus`.
- Host memory looks full: this is shared with the GPU. Compare `node_memory_MemAvailable_bytes` with the ship-set budget in [models.md](models.md).

Metrics are for a trusted LAN. Prometheus has no authentication and Grafana allows anonymous viewing.
