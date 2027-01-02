#!/usr/bin/env bash
# Shared compose profile helpers for sparkstack.sh and the memory watchdog.
# `docker compose --profile X ps` does NOT filter by profile (it lists every
# running container in the project), so match the profile's service names.

compose_services_for() {
  case "$1" in
    llm)     echo "spark-cu" ;;
    vision)  echo "image-flux3" ;;
    audio)   echo "whisper-x nemotron-diarizer tts-zonos3 tts-api" ;;
    utility) echo "d1-decide embeddings reranker" ;;
    status)  echo "status dozzle prometheus grafana node-exporter gpu-exporter" ;;
    apps)    echo "litellm litellm-db librechat librechat-db meilisearch code-interpreter vectordb rag_api rag-rerank searxng lightpanda docling web-scraper ddgs" ;;
    tunnel)  echo "cloudflared" ;;
    tools)   echo "tools" ;;
    *) return 1 ;;
  esac
}

profile_running() {
  local services svc
  services="$(compose_services_for "$1" || true)"
  [ -n "$services" ] || return 1
  for svc in $services; do
    if [ -n "$(docker compose -p sparkstack ps -q --status running "$svc" 2>/dev/null)" ]; then
      return 0
    fi
  done
  return 1
}

service_running() {
  [ -n "$(docker compose -p sparkstack ps -q --status running "$1" 2>/dev/null)" ]
}

# Profiles the memory watchdog stopped (scripts/watchdog.sh), oldest shed
# first. It restarts them once available memory recovers; `down` clears the
# list and `up` drops the profiles it starts by hand.
watchdog_shed_file() {
  printf '%s/data/watchdog.shed\n' "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
}

watchdog_forget() { # profile...
  local file; file="$(watchdog_shed_file)"
  [ -s "$file" ] || return 0
  local p kept=() skip a svcs svc
  while read -r p; do
    skip=0
    for a in "$@"; do
      [ "$p" = "$a" ] && skip=1
      svcs="$(compose_services_for "$a" || true)"
      for svc in $svcs; do
        [ "$p" = "$svc" ] && skip=1
      done
    done
    [ "$skip" = 1 ] || kept+=("$p")
  done <"$file"
  if [ "${#kept[@]}" -gt 0 ]; then
    printf '%s\n' "${kept[@]}" >"$file"
  else
    rm -f "$file"
  fi
}

watchdog_clear() {
  local file; file="$(watchdog_shed_file)"
  rm -f "$file" "${file%.shed}.ok"
}
