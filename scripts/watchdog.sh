#!/usr/bin/env bash
# SparkStack host memory watchdog.
#
# Runs on the HOST, not in a container: on unified memory the danger is the host itself
# sliding into unreclaimable memory, and a container cannot rescue the host it is starving.
#
# Driven by watchdog.timer (~30s). Each run:
#   - read MemAvailable from /proc/meminfo
#   - if below the threshold, shed in product order: vision (bursty, biggest
#     non-chat profile) first, then audio, then utility services individually
#     (d1-decide, embeddings, reranker — several GB of restartable llama-server
#     models), then the chat model last. The chat service is the product — it
#     dies last, only when the host would otherwise thrash. Status is never
#     touched.
#   - once available memory has recovered and stayed above the resume line,
#     restart what was shed one entry per run, most recently shed first (so the
#     chat model comes back before audio and vision).
#   - append every action to ./data/watchdog.log
#
# The spark.cu chat container (`llm` profile) is the memory anchor; vision is
# the cold profile, audio ships warm by default, and utility services are shed
# one at a time before chat (decision model, embeddings, reranker). This only
# fires when something outside the plan is eating memory.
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
    [ -n "${SPARKSTACK_RESUME_MB:-}" ] && envs+=(SPARKSTACK_RESUME_MB="$SPARKSTACK_RESUME_MB")
    [ -n "${SPARKSTACK_RESUME_RUNS:-}" ] && envs+=(SPARKSTACK_RESUME_RUNS="$SPARKSTACK_RESUME_RUNS")
    exec runuser -u "$owner" -- env "${envs[@]}" /bin/bash "$self" "$@"
  fi
fi
cd "$COMPOSE_DIR"
. "$COMPOSE_DIR/scripts/compose-profiles.sh"

# 10 GiB: must sit ABOVE the host earlyoom kill line (5% of ~122 GiB ≈ 6.2 GiB),
# which SIGTERMs the biggest process — the chat engine — otherwise the engine
# dies mid-generation before this watchdog can shed anything gracefully.
THRESHOLD_MB="${SPARKSTACK_MIN_MB:-10240}"   # 10 GiB
# A shed profile restarts only after available memory has held above this line
# for RESUME_RUNS consecutive runs (~5 min at the 30s cadence). Twice the shed
# line, so the restarted model does not immediately trigger another shed.
RESUME_MB="${SPARKSTACK_RESUME_MB:-20480}"    # 20 GiB
RESUME_RUNS="${SPARKSTACK_RESUME_RUNS:-10}"
LOG="$COMPOSE_DIR/data/watchdog.log"
SHED_FILE="$(watchdog_shed_file)"   # profiles this watchdog stopped, oldest first
OK_FILE="${SHED_FILE%.shed}.ok"     # consecutive runs above the resume line
mkdir -p "$(dirname "$LOG")"

# The compose file fail-fasts on a missing HF_TOKEN (${HF_TOKEN:?}); the watchdog must
# still be able to stop services when .env is absent or incomplete, so provide a dummy.
export HF_TOKEN="${HF_TOKEN:-watchdog-no-token}"

avail_kb="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
avail_mb=$(( avail_kb / 1024 ))
ts="$(date -Is)"

shed() { # profile: stop it and remember it for the restart path
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> docker compose --profile $1 stop" >>"$LOG"
  docker compose --profile "$1" stop
  printf '%s\n' "$1" >>"$SHED_FILE"
}

shed_service() { # service in the utility profile: stop just it
  echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -> docker compose --profile utility stop $1" >>"$LOG"
  docker compose --profile utility stop "$1"
  printf '%s\n' "$1" >>"$SHED_FILE"
}

if [ "$avail_mb" -lt "$THRESHOLD_MB" ]; then
  rm -f "$OK_FILE"
  if profile_running vision; then
    shed vision
  elif profile_running audio; then
    shed audio
  elif service_running d1-decide; then
    shed_service d1-decide
  elif service_running embeddings; then
    shed_service embeddings
  elif service_running reranker; then
    shed_service reranker
  elif profile_running llm; then
    # Last resort: the chat model. Stopping this is better than an OOM kill.
    shed llm
  else
    echo "$ts low memory (${avail_mb} MiB < ${THRESHOLD_MB}) -- no heavy profile running" >>"$LOG"
  fi
  exit 0
fi

# Memory is fine: restart what was shed, most recent first, one per run.
[ -s "$SHED_FILE" ] || exit 0
if [ "$avail_mb" -lt "$RESUME_MB" ]; then
  rm -f "$OK_FILE"
  exit 0
fi
ok="$(cat "$OK_FILE" 2>/dev/null || true)"
ok=$(( ${ok:-0} + 1 ))
if [ "$ok" -lt "$RESUME_RUNS" ]; then
  echo "$ok" >"$OK_FILE"
  exit 0
fi
rm -f "$OK_FILE"
entry="$(tail -n 1 "$SHED_FILE")"
case "$entry" in
  d1-decide|embeddings|reranker)
    start_cmd=(docker compose --profile utility start "$entry")
    ;;
  *)
    start_cmd=(docker compose --profile "$entry" start)
    ;;
esac
if "${start_cmd[@]}"; then
  # Drop the last line: the entry just restarted.
  sed -i '$ d' "$SHED_FILE"
  echo "$ts memory recovered (${avail_mb} MiB >= ${RESUME_MB} for ${RESUME_RUNS} runs) -> ${start_cmd[*]}" >>"$LOG"
else
  echo "$ts memory recovered (${avail_mb} MiB) but ${start_cmd[*]} failed; retrying after ${RESUME_RUNS} more runs" >>"$LOG"
fi
