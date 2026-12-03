#!/usr/bin/env bash
# Write the GPU fields that work on GB10 to node-exporter's textfile collector.
set -euo pipefail

ROOT="${SPARKSTACK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
OUT="${1:-$ROOT/data/node-exporter/textfile/gpu.prom}"
TMP="${OUT}.tmp"
mkdir -p "$(dirname "$OUT")"

sample=""
up=0
if command -v nvidia-smi >/dev/null 2>&1 \
  && sample="$(nvidia-smi --query-gpu=index,utilization.gpu,temperature.gpu,power.draw,clocks.sm --format=csv,noheader,nounits 2>/dev/null)"; then
  up=1
fi

{
  cat <<'HEADER'
# HELP nvidia_gpu_metrics_up Whether nvidia-smi returned a sample
# TYPE nvidia_gpu_metrics_up gauge
# HELP nvidia_gpu_utilization_percent GPU utilization in percent
# TYPE nvidia_gpu_utilization_percent gauge
# HELP nvidia_gpu_temperature_celsius GPU temperature in Celsius
# TYPE nvidia_gpu_temperature_celsius gauge
# HELP nvidia_gpu_power_draw_watts GPU power draw in watts
# TYPE nvidia_gpu_power_draw_watts gauge
# HELP nvidia_gpu_sm_clock_mhz GPU SM clock in MHz
# TYPE nvidia_gpu_sm_clock_mhz gauge
# HELP nvidia_gpu_metrics_timestamp_seconds Last successful collector run
# TYPE nvidia_gpu_metrics_timestamp_seconds gauge
HEADER
  echo "nvidia_gpu_metrics_up $up"
  if [ "$up" -eq 1 ]; then
    printf '%s\n' "$sample" | awk -F', ' '
      BEGIN {
        name[2] = "nvidia_gpu_utilization_percent"
        name[3] = "nvidia_gpu_temperature_celsius"
        name[4] = "nvidia_gpu_power_draw_watts"
        name[5] = "nvidia_gpu_sm_clock_mhz"
      }
      NF >= 5 {
        gpu = $1
        gsub(/[\[\] ]/, "", gpu)
        for (i = 2; i <= 5; i++) {
          v = $i
          gsub(/[\[\] ]/, "", v)
          if (v == "" || v == "N/A") continue
          printf "%s{gpu=\"%s\"} %s\n", name[i], gpu, v
        }
      }
    '
  fi
  echo "nvidia_gpu_metrics_timestamp_seconds $(date +%s)"
} > "$TMP"
mv "$TMP" "$OUT"
