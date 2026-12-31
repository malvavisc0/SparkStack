#!/usr/bin/env bash
# Show the engine's per-request log lines (SPARK_REQUEST_LOG=1 on spark-cu).
# Usage: scripts/engine_requests.sh [lines] [since]   e.g. ... 50 10m
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker logs ${2:+--since "$2"} sparkstack-spark-cu-1 2>&1 \
  | grep -F "[spark.cu] req " | tail -n "${1:-40}" | cut -c1-400
