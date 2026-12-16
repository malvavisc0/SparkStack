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
# The chat model (Strata / Qwen4-35B-A3B, ~43 GiB model+cache) is the memory anchor;
# vision is the cold profile, audio ships warm by default but is still shed after
# vision under pressure. This only fires when something outside the plan is
# eating memory.
set -euo pipefail

COMPOSE_DIR="${SPARKSTACK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
# Systemd runs this as root, but Strata and Docker belong to the stack owner.
# Re-exec as that user so $HOME/.local/bin/strata and the runtime state match.
if [ "$(id -u)" -eq 0 ]; then
  owner="$(stat -c %U "$COMPOSE_DIR")"
  if [ "$owner" != "root" ]; then
    self="$(readlink -f "$0")"
    home="$(getent passwd "$owner" | cut -d: -f6)"
    envs=(HOME="$home" SPARKSTACK_DIR="$COMPOSE_DIR")
    [ -n "${STRATA_BIN:-}" ] && envs+=(STRATA_BIN="$STRATA_BIN")
    [ -n "${SPARKSTACK_MIN_MB:-}" ] && envs+=(SPARKSTACK_MIN_MB="$SPARKSTACK_MIN_MB")
    exec runuser -u "$owner" -- env "${envs[@]}" /bin/bash "$self" "$@"
  fi
fi
cd "$COMPOSE_DIR"
. "$COMPOSE_DIR/scripts/compose-profiles.sh"

THRESHOLD_MB="${SPARKSTACK_MIN_MB:-3072}"   # 3 GiB
LOG="$COMPOSE_DIR/data/watchdog.log"
mkdir -p "$(dirname "$LOG")"

STRATA_BIN="${STRATA_BIN:-$HOME/.local/bin/strata}"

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
elif curl -fsS -m 3 http://localhost:9193/health >/dev/null 2>&1; then
  # Last resort: the chat model. Stopping this is better than an OOM kill.
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> strata runtime stop (chat shed last)" >>"$LOG"
  "$STRATA_BIN" runtime stop --profile sparkstack >>"$LOG" 2>&1 || {
    echo "$ts strata runtime stop failed via $STRATA_BIN" >>"$LOG"
    exit 1
  }
else
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -- no heavy profile running" >>"$LOG"
fi
