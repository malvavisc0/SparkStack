#!/usr/bin/env bash
# SparkStack host memory watchdog.
#
# Runs on the HOST, not in a container: on unified memory the danger is the host itself
# sliding into unreclaimable memory, and a container cannot rescue the host it is starving.
#
# Driven by watchdog.timer (~30s). Each run:
#   - read MemAvailable from /proc/meminfo
#   - if below the threshold, shed in product order: vision (bursty, biggest
#     non-chat profile) first, then audio, then the chat model as a last resort.
#     The chat service is the product — it dies last, only when the host would
#     otherwise thrash. Utility and status are never touched.
#   - append every action to ./data/watchdog.log
#
# The AEON4 chat container (`llm` profile) is the memory anchor; vision is the
# cold profile, audio ships warm by default but is still shed after vision under
# pressure. This only fires when something outside the plan is eating memory.
set -euo pipefail

COMPOSE_DIR="${SPARKSTACK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
# Systemd runs this as root, but Docker belongs to the stack owner.
# Re-exec as that user so compose state matches.
if [ "$(id -u)" -eq 0 ]; then
  owner="$(stat -c %U "$COMPOSE_DIR")"
  if [ "$owner" != "root" ]; then
    self="$(readlink -f "$0")"
    home="$(getent passwd "$owner" | cut -d: -f6)"
    envs=(HOME="$home" SPARKSTACK_DIR="$COMPOSE_DIR")
    [ -n "${SPARKSTACK_MIN_MB:-}" ] && envs+=(SPARKSTACK_MIN_MB="$SPARKSTACK_MIN_MB")
    exec runuser -u "$owner" -- env "${envs[@]}" /bin/bash "$self" "$@"
  fi
fi
cd "$COMPOSE_DIR"
. "$COMPOSE_DIR/scripts/compose-profiles.sh"

# 10 GiB: must sit ABOVE the host earlyoom kill line (5% of ~122 GiB ≈ 6.2 GiB),
# which SIGTERMs the biggest process — the chat engine — otherwise the engine
# dies mid-generation before this watchdog can shed anything gracefully.
THRESHOLD_MB="${SPARKSTACK_MIN_MB:-10240}"   # 10 GiB
LOG="$COMPOSE_DIR/data/watchdog.log"
mkdir -p "$(dirname "$LOG")"

# The compose file fail-fasts on a missing HF_TOKEN (${HF_TOKEN:?}); the watchdog must
# still be able to stop services when .env is absent or incomplete, so provide a dummy.
export HF_TOKEN="${HF_TOKEN:-watchdog-no-token}"

avail_kb="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
avail_mb=$(( avail_kb / 1024 ))
ts="$(date -Is)"

# Healthy: nothing to do.
if [ "$avail_mb" -ge "$THRESHOLD_MB" ]; then
  exit 0
fi

if profile_running vision; then
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> docker compose --profile vision stop" >>"$LOG"
  docker compose --profile vision stop
elif profile_running audio; then
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> docker compose --profile audio stop" >>"$LOG"
  docker compose --profile audio stop
elif profile_running llm; then
  # Last resort: the chat model. Stopping this is better than an OOM kill.
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> docker compose --profile llm stop (chat shed last)" >>"$LOG"
  docker compose --profile llm stop
else
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -- no heavy profile running" >>"$LOG"
fi
