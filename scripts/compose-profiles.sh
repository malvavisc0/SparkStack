#!/usr/bin/env bash
# Shared compose profile helpers for sparkstack.sh and the memory watchdog.
# `docker compose --profile X ps` does NOT filter by profile (it lists every
# running container in the project), so match the profile's service names.

compose_services_for() {
  case "$1" in
    llm)     echo "aeon4" ;;
    vision)  echo "image-flux3" ;;
    audio)   echo "whisper-x nemotron-diarizer tts-zonos3 tts-api" ;;
    utility) echo "d1-decide embeddings reranker" ;;
    status)  echo "status dozzle prometheus grafana node-exporter gpu-exporter" ;;
    apps)    echo "litellm litellm-db librechat librechat-db meilisearch code-interpreter vectordb rag_api rag-rerank searxng lightpanda docling web-scraper" ;;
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
