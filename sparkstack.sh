#!/usr/bin/env bash
# SparkStack manager — install, update, download, build, run.
#
# Host orchestration only: nothing here compiles anything. The build happens inside
# Docker (./Dockerfile); this script just drives docker compose and fetches models.
#
#   ./sparkstack.sh install          # first-time setup: .env, layout, models, build, up
#   ./sparkstack.sh install --persist # first-time setup, then enable start-on-boot
#   ./sparkstack.sh update           # pull fresh base images, rebuild, recreate running profiles
#   ./sparkstack.sh prepare          # create the folder layout (all inside this repo)
#   ./sparkstack.sh download [group] # fetch models via uvx (all|llm|image|utility|audio); llm = Strata chat via scripts/strata-install.sh
#   ./sparkstack.sh source           # OPTIONAL: clone llama.cpp + sd.cpp into ./vendor for pinning
#   ./sparkstack.sh build            # docker compose build
#   ./sparkstack.sh server          # print the LAN IP + every endpoint, ready to paste
#   ./sparkstack.sh up [profiles...] # start (default: chat + utility + status; vision/audio are cold)
#   ./sparkstack.sh persist [--print] # install/enable start-on-boot for the ship set (--print: show the unit)
#   ./sparkstack.sh down             # stop everything
#   ./sparkstack.sh status           # docker compose ps
#   ./sparkstack.sh logs <service>   # follow logs for a service
#   ./sparkstack.sh test             # functional checks + first-request warmup per service
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
. "$ROOT/scripts/compose-profiles.sh"

ENV_FILE="$ROOT/.env"
MODELS_DIR="$ROOT/models"
VENDOR_DIR="$ROOT/vendor"

LLAMA_URL="https://github.com/ggml-org/llama.cpp"
SD_URL="https://github.com/leejet/stable-diffusion.cpp"

# Every profile that has buildable services (so `build` covers them all).
BUILD_PROFILES=(vision utility tools audio)
# Chat (Strata/Flash-Next), utility and status are the ship set. vision and
# audio are cold profiles — start them on demand (`./sparkstack.sh up vision
# audio`): Flash-Next's 77 GiB expert cache leaves no room for them resident.
DEFAULT_UP_PROFILES=(llm utility status)

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarn:\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

load_env() {
  if [ -f "$ENV_FILE" ]; then
    set -a; . "$ENV_FILE"; set +a
  fi
}

ensure_env() {
  if [ ! -f "$ENV_FILE" ]; then
    log "creating .env from .env.example"
    cp "$ROOT/.env.example" "$ENV_FILE"
    die "edit '$ENV_FILE' (set HF_TOKEN) and run again"
  fi
  load_env
  case "${HF_TOKEN:-}" in
    ""|hf_xxxx*) warn "HF_TOKEN is not set — the gated FLUX.3 download will fail";;
  esac
  case "${LLM_API_KEY:-}" in
    ""|key-xxxx*) warn "LLM_API_KEY is unset or is the .env.example placeholder — set a real key (chat clients and compose need it)";;
  esac
}

ensure_docker() {
  have docker || die "docker is not installed"
  docker compose version >/dev/null 2>&1 || die "docker compose v2 is not available"
  docker info >/dev/null 2>&1 || die "cannot talk to the Docker daemon (is it running? are you in the docker group?)"
}

# ───────────────────────────── requirements ─────────────────────────────
# Preconditions, not installables: the DGX Spark ships Ubuntu with git and curl;
# installing system packages via sudo from a driver script is surprising behavior.
ensure_git()   { have git   || die "git is required (apt install git)"; }
ensure_curl()  { have curl  || die "curl is required (apt install curl)"; }
ensure_uv() {
  have uvx && return 0
  log "installing uv for the current user (https://docs.astral.sh/uv/)"
  ensure_curl
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  have uvx || die "uv installed but uvx not on PATH — add ~/.local/bin to PATH and retry"
}

hf() { uvx --from 'huggingface_hub[cli]' hf "$@"; }

# ───────────────────────────── sources (optional) ─────────────────────────────
# The Docker build clones its own copies. ./vendor is only for inspecting or pinning
# commits — never fetched during install.
clone_or_update() { # url dir ref
  local url="$1" dir="$2" ref="$3"
  if [ -d "$dir/.git" ]; then
    log "updating $(basename "$dir") -> $ref"
    git -C "$dir" fetch --depth 1 origin "$ref" 2>/dev/null || git -C "$dir" fetch --tags origin
    git -C "$dir" checkout -q FETCH_HEAD 2>/dev/null || git -C "$dir" checkout -q "$ref"
  else
    log "cloning $(basename "$dir") @ $ref"
    git clone --recursive "$url" "$dir"
    git -C "$dir" checkout -q "$ref" 2>/dev/null || true
  fi
  git -C "$dir" submodule update --init --recursive >/dev/null 2>&1 || true
}

fetch_source() {
  ensure_git
  load_env
  mkdir -p "$VENDOR_DIR"
  clone_or_update "$LLAMA_URL" "$VENDOR_DIR/llama.cpp" "${LLAMA_REF:-master}"
  clone_or_update "$SD_URL"    "$VENDOR_DIR/stable-diffusion.cpp" "${SD_REF:-master}"
  log "sources in $VENDOR_DIR (optional — the Docker build clones upstream itself)"
}

# ───────────────────────────── layout ─────────────────────────────
# Everything the stack needs lives inside the project folder. This creates the tree;
# models are downloaded into it by ./sparkstack.sh download (incl. the TTS model) and
# by WhisperX on its first run. config/tts/ holds the TTS voice aliases.
prepare_layout() {
  log "creating folder layout"
  mkdir -p "$ROOT/models/strata" "$ROOT/models/d1-2B" \
            "$ROOT/models/embeddinggemma-2" "$ROOT/models/flux3" \
            "$ROOT/models/flux3/loras" "$ROOT/models/flux3/upscalers" \
            "$ROOT/models/reranker" "$ROOT/models/tts" \
            "$ROOT/data" "$ROOT/data/node-exporter/textfile" "$ROOT/data/prometheus" \
            "$ROOT/config/tts" "$ROOT/config/sd"
  log "layout ready — models/ data/ are git-ignored"
}

# ───────────────────────────── models ─────────────────────────────
download_models() { # group: all|llm|image|utility|audio
  local group="${1:-all}"
  case "$group" in
    all|llm|image|utility|audio) ;;
    *) die "unknown download group '$group' (all|llm|image|utility|audio)" ;;
  esac
  ensure_uv
  load_env
  [ -n "${HF_TOKEN:-}" ] && export HF_TOKEN

  dl() { log "download $1"; mkdir -p "$2"; hf download "$1" "${@:3}" --local-dir "$2"; }

  case "$group" in
    all|llm)
      # Chat + vision: Qwen3.8-Flash-Next on Strata (host service, :9193).
      # Installs the terminal, the GB10 engine and the model weights.
      log "chat model (Strata / Flash-Next) via scripts/strata-install.sh"
      "$ROOT/scripts/strata-install.sh" ;;
  esac
  case "$group" in
    all|utility)
      dl LiquidAI/d1-2B-GGUF           "$MODELS_DIR/d1-2B"          --include '*Q8_0*'
      dl unsloth/embeddinggemma-2-GGUF "$MODELS_DIR/embeddinggemma-2" --include '*Q8_0*'
      dl Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp \
         "$MODELS_DIR/reranker" --include 'Qwen3-Reranker-0.6B.Q8_0.gguf' ;;
  esac
  case "$group" in
    all|image)
      dl unsloth/flux-3-image-klein-GGUF   "$MODELS_DIR/flux3" --include 'flux-3-image-klein-Q8_0.gguf'
      # text encoder — exact file, so the mmproj (vision projector) is NOT pulled in
      dl Qwen/Qwen3-VL-4B-Instruct-GGUF    "$MODELS_DIR/flux3" --include 'Qwen3VL-4B-Instruct-Q8_0.gguf'
      # VAE — from the same FLUX.3 repo you license anyway; NOT unsloth (GGUF only, no AE)
      dl black-forest-labs/flux-3-image-klein "$MODELS_DIR/flux3" --include 'ae.safetensors' ;;
  esac
  case "$group" in
    all|audio)
      # ZONOS3-Mini native ggml server (CPU-only): mixed Q4_0-expert/Q8_0-mixer
      # backbone, default keep2 decoder, companion files and default voices.
      # The directory name is the compose mount for models/tts/ZONOS3-Mini/gguf.
      local tts_dir="$MODELS_DIR/tts/ZONOS3-Mini"
      dl Zyphra/ZONOS3-Mini "$tts_dir" \
         gguf/backbone-ptq.gguf gguf/zac-keep2.gguf \
         gguf/spk-encoder.gguf gguf/steer.gguf
      dl Zyphra/ZONOS3-Mini "$tts_dir" --include 'gguf/voices/*' ;;
  esac
  verify_models "$group"
}

# Every model file the compose services reference — checked against $MODELS_DIR.
verify_models() { # group
  local group="${1:-all}" missing=0 name
  local files=()
  case "$group" in
    all|llm)
      files+=(
        strata/models/Maximilian228--Qwen3.8-Flash-Next-NVFP4-GPTQ-Strata/pack/experts.bin
        strata/models/Maximilian228--Qwen3.8-Flash-Next-NVFP4-GPTQ-Strata/pack/dense.bin
        strata/models/mmproj-Qwen3.8-Flash-Next-BF16.gguf
      ) ;;
  esac
  case "$group" in
    all|utility)
      files+=(
        d1-2B/d1-2B-Q8_0.gguf
        d1-2B/mmproj-d1-2B-Q8_0.gguf
        embeddinggemma-2/embeddinggemma-2-Q8_0.gguf
        embeddinggemma-2/mmproj-Q8_0.gguf
        reranker/Qwen3-Reranker-0.6B.Q8_0.gguf
      ) ;;
  esac
  case "$group" in
    all|image)
      files+=(
        flux3/flux-3-image-klein-Q8_0.gguf
        flux3/Qwen3VL-4B-Instruct-Q8_0.gguf
        flux3/ae.safetensors
      ) ;;
  esac
  case "$group" in
    all|audio)
      files+=(
        tts/ZONOS3-Mini/gguf/backbone-ptq.gguf
        tts/ZONOS3-Mini/gguf/zac-keep2.gguf
        tts/ZONOS3-Mini/gguf/spk-encoder.gguf
        tts/ZONOS3-Mini/gguf/steer.gguf
        tts/ZONOS3-Mini/gguf/voices/English/Imogen_en-British_F_1.embedding.npy
        tts/ZONOS3-Mini/gguf/voices/German/Liesel_de_F_1.embedding.npy
        tts/ZONOS3-Mini/gguf/voices/Spanish/Ximena_es_F_1.embedding.npy
      ) ;;
  esac
  for name in "${files[@]}"; do
    if [ ! -f "$MODELS_DIR/$name" ]; then
      warn "missing: models/$name"
      missing=1
    fi
  done
  if [ "$missing" = 1 ]; then
    die "model files missing — re-run the download for that group (downloads resume where they left off)"
  fi
  log "all model files for group '$group' present"
}

# ───────────────────────────── server info ─────────────────────────────
# The Spark is a server: clients on the LAN reach it by IP, never localhost.
server_ip() {
  ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}'
}

print_endpoints() {
  local ip; ip="$(server_ip)"
  [ -n "$ip" ] || { warn "could not detect the LAN IP"; ip="<spark-ip>"; }
  cat <<EOF

SparkStack server — $ip
Point your services and agents at these endpoints:

  chat + vision .... http://$ip:9193/v1/chat/completions
  decisions ........ http://$ip:9194/v1/systemone
  embeddings ....... http://$ip:9195/v1/embeddings
  images ............ http://$ip:9196/v1/images/generations
  reranking ......... http://$ip:9198/v1/rerank
  speech-to-text ... http://$ip:9191/transcribe
  text-to-speech ... http://$ip:9192/v1/audio/speech
  status page ...... http://$ip:9190
  metrics .......... http://$ip:9199
  dashboards ....... http://$ip:9200
  container logs ... http://$ip:9197
EOF
}

# ───────────────────────────── strata (host chat) ─────────────────────────────
# Chat + vision (Qwen3.8-Flash-Next) runs on the HOST via Strata (installed by
# scripts/strata-install.sh, pinned by STRATA_REF): the engine talks to the
# driver directly, so compose cannot own it. Profile `llm` means this service.
STRATA_BIN="${STRATA_BIN:-$HOME/.local/bin/strata}"
STRATA_PROFILE="sparkstack"

strata_running() {
  [ "$(curl -fsS -m 5 http://localhost:9193/health 2>/dev/null \
      | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null)" = "ok" ]
}

# The prometheus compose service bind-mounts this file; if it is missing when
# compose starts, Docker creates a DIRECTORY in its place and the scrape breaks.
# The file stays 644 for the container's `nobody` user; the private directory
# keeps other host accounts from reading the bearer token.
strata_write_token() {
  load_env
  [ -d data/prometheus/strata_token ] && rm -rf data/prometheus/strata_token
  mkdir -p data/prometheus
  chmod 700 data/prometheus
  printf '%s' "${LLM_API_KEY:-}" > data/prometheus/strata_token
  chmod 644 data/prometheus/strata_token
}

# Locate the run config Strata actually installed: the install root can move
# with STRATA_INSTALL_DIR/XDG, so do not assume the default folder.
strata_run_config() {
  "$STRATA_BIN" models list --output json 2>/dev/null | python3 -c '
import json, sys
for model in json.load(sys.stdin).get("models", []):
    path = model.get("source_config", "")
    if path.rsplit("/", 1)[-1] == "strata-nvfp4-nvfp4.json":
        print(path)
        break
' 2>/dev/null
}

# The serving profile is local state (like any Strata install); recreate it on
# a fresh machine. The run config is written by scripts/strata-install.sh.
strata_ensure_profile() {
  if ! "$STRATA_BIN" profile list 2>/dev/null | grep -q '^sparkstack'; then
    local cfg
    cfg="$(strata_run_config || true)"
    [ -n "$cfg" ] || cfg="$HOME/.local/share/strata/install/strata-nvfp4-nvfp4.json"
    [ -f "$cfg" ] || die "strata run config missing — run: ./scripts/strata-install.sh"
    log "strata: creating serving profile 'sparkstack'"
    "$STRATA_BIN" profile create sparkstack --from-config "$cfg"
    "$STRATA_BIN" profile set sparkstack port=9193 host=0.0.0.0 --quiet || true
  fi
}

strata_up() {
  load_env
  [ -x "$STRATA_BIN" ] || die "strata is not installed — run: ./scripts/strata-install.sh"
  strata_write_token
  if strata_running; then log "strata: already serving on :9193"; return 0; fi
  strata_ensure_profile
  [ -n "${LLM_API_KEY:-}" ] || die "LLM_API_KEY is not set — set it in .env before starting chat"
  log "strata: starting profile '$STRATA_PROFILE' on :9193 (first load ~2 min)"
  STRATA_API_KEY="$LLM_API_KEY" "$STRATA_BIN" runtime start --profile "$STRATA_PROFILE" --wait 300
}

strata_down() {
  [ -x "$STRATA_BIN" ] || return 0
  if "$STRATA_BIN" runtime status --profile "$STRATA_PROFILE" >/dev/null 2>&1; then
    log "strata: stopping"
    "$STRATA_BIN" runtime stop --profile "$STRATA_PROFILE" || true
  fi
}

strata_status() {
  if [ -x "$STRATA_BIN" ]; then
    "$STRATA_BIN" runtime status --profile "$STRATA_PROFILE" 2>/dev/null | tail -2 || true
  else
    echo "strata: not installed (./scripts/strata-install.sh)"
  fi
}

# ───────────────────────────── compose ─────────────────────────────
build() {
  ensure_docker
  local args=(); for p in "${BUILD_PROFILES[@]}"; do args+=(--profile "$p"); done
  # --pull refreshes build base images.
  log "docker compose ${args[*]} build --pull"
  docker compose "${args[@]}" build --pull
}

remove_retired_chat_container() {
  local ids
  ids="$(docker ps -aq \
    --filter 'label=com.docker.compose.project=sparkstack' \
    --filter 'label=com.docker.compose.service=llm-coder390' 2>/dev/null || true)"
  [ -n "$ids" ] || return 0
  log "strata: removing retired llm-coder390 container"
  # shellcheck disable=SC2086
  docker rm -f $ids >/dev/null
}

up() {
  ensure_docker
  local profiles=("$@")
  [ ${#profiles[@]} -eq 0 ] && profiles=("${DEFAULT_UP_PROFILES[@]}")
  local want_llm=0 p
  local compose_profiles=()
  for p in "${profiles[@]}"; do
    if [ "$p" = "llm" ]; then
      want_llm=1
    else
      compose_profiles+=("$p")
    fi
  done
  # Before compose: the prometheus service bind-mounts the token file, and a
  # keyless first start must not leave Docker to create a directory there.
  strata_write_token
  # Validate the host chat before starting any compose service, so a missing
  # Strata install or key cannot leave the stack half-started.
  if [ "$want_llm" = 1 ]; then
    [ -x "$STRATA_BIN" ] || die "strata is not installed — run: ./scripts/strata-install.sh"
    [ -n "${LLM_API_KEY:-}" ] || die "LLM_API_KEY is not set — set it in .env before starting chat"
    strata_ensure_profile
  fi
  # `llm` is the host Strata process, not a compose service. Passing it alone to
  # compose makes Compose exit with "no service selected" before Strata starts.
  if [ ${#compose_profiles[@]} -gt 0 ]; then
    local args=(); for p in "${compose_profiles[@]}"; do args+=(--profile "$p"); done
    # --remove-orphans: cleans up containers left by renamed/removed services
    # (e.g. the retired llm-coder390 container)
    log "docker compose ${args[*]} up -d --remove-orphans"
    docker compose "${args[@]}" up -d --remove-orphans
  else
    log "no compose services selected; starting Strata only"
  fi
  if [ "$want_llm" = 1 ]; then
    # `up llm` skips the compose call, so clean up the retired chat container
    # explicitly before Strata tries to bind :9193.
    remove_retired_chat_container
    strata_up
  fi
}

# Every profile, so `down` actually stops everything (bare `docker compose
# down` ignores services in non-default profiles).
DOWN_PROFILES=(audio utility status llm vision tools)

down() {
  ensure_docker
  strata_down
  local args=(); for p in "${DOWN_PROFILES[@]}"; do args+=(--profile "$p"); done
  log "docker compose ${args[*]} down --remove-orphans"
  docker compose "${args[@]}" down --remove-orphans
}
ps()      { ensure_docker; docker compose ps; strata_status; }
logs()    { ensure_docker; [ $# -ge 1 ] || die "usage: ./sparkstack.sh logs <service>"; docker compose logs -f "$@"; }

# ───────────────────────────── tests ─────────────────────────────
# Functional check + warmup per endpoint. The first request on each service
# pays lazy-init costs (CUDA graph capture, first-batch kernels, JIT paths);
# after `test`, real traffic gets warm latencies. Skips services that aren't
# up (start them with: ./sparkstack.sh up [profiles...]).
TEST_FAILURES=0

post_json() { # port path json -> prints response body
  local auth=()
  [ -n "${LLM_API_KEY:-}" ] && auth=(-H "Authorization: Bearer ${LLM_API_KEY}")
  curl -fsS -m 300 -H 'Content-Type: application/json' "${auth[@]}" -d "$3" "http://localhost:$1$2"
}

test_service() { # name  — runs one check; records failure
  local name="$1"
  case "$name" in
    d1-decide|embeddings|reranker|llm-strata|image-flux3|whisper-x|tts-zonos3|status|prometheus|grafana|gpu-exporter) ;;
    *) die "unknown service '$name' (d1-decide|embeddings|reranker|llm-strata|image-flux3|whisper-x|tts-zonos3|status|prometheus|grafana|gpu-exporter)" ;;
  esac
  if [ "$name" = "llm-strata" ]; then
    if ! strata_running; then
      warn "llm-strata: not running — skipping (start it with: ./sparkstack.sh up llm)"
      TEST_SKIPPED=$((TEST_SKIPPED+1))
      return 0
    fi
  elif [ "$(compose_ps_status "$name")" != "running" ]; then
    warn "$name: not running — skipping (start it with: ./sparkstack.sh up)"
    TEST_SKIPPED=$((TEST_SKIPPED+1))
    return 0
  fi
  log "testing $name"
  "check_$name" || { warn "$name: FAILED"; TEST_FAILURES=$((TEST_FAILURES+1)); return 1; }
}

compose_ps_status() { # service -> running|other
  docker compose -p sparkstack ps --format '{{.Service}} {{.Status}}' 2>/dev/null \
    | awk -v s="$1" '$1==s {print ($2=="Up"||$2=="Restarting") ? "running" : "other"; found=1} END {if(!found) print "other"}'
}

svc_port() { # service [container_port=8080] -> mapped host port
  docker compose -p sparkstack port "$1" "${2:-8080}" 2>/dev/null | sed 's/.*://'
}

wait_healthy() { # service timeout_s — wait for compose healthcheck
  local svc="$1" timeout="${2:-300}" waited=0
  while [ "$waited" -lt "$timeout" ]; do
    [ "$(compose_ps_status "$svc")" = "running" ] || return 1
    if docker compose -p sparkstack ps --format '{{.Service}} {{.Status}}' 2>/dev/null \
        | awk -v s="$svc" -v r="0" '$1==s && $0 ~ /\(healthy\)/ {r=1} END {exit !r}'; then
      return 0
    fi
    sleep 5; waited=$((waited+5))
  done
  return 1
}

# d1-decide: health + text and video decisions (warms the systemone route)
check_d1-decide() {
  local port reply video_b64
  port="$(svc_port d1-decide)" && curl -fsS -m 10 "http://localhost:$port/health" >/dev/null \
 && reply="$(post_json "$port" /v1/systemone '{"state":"warmup","questions":{"ready":{"type":"noul","instructions":"Is the service ready?"}}}')" \
 && echo "$reply" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert "answers" in d' \
 && video_b64="$(docker compose exec -T d1-decide sh -c 'ffmpeg -loglevel error -f lavfi -i testsrc=size=64x64:rate=4 -t 1 -pix_fmt yuv420p -y /tmp/decide-test.mp4 && base64 -w0 /tmp/decide-test.mp4 && rm -f /tmp/decide-test.mp4')" \
 && reply="$(post_json "$port" /v1/systemone "{\"state\":null,\"files\":[\"data:video/mp4;base64,${video_b64}\"],\"questions\":{\"motion\":{\"type\":\"noul\",\"instructions\":\"Does the clip show motion?\"}}}")" \
 && echo "$reply" | python3 -c 'import json,sys; p=json.load(sys.stdin)["answers"]["motion"]["noul"]; assert 0.0 <= p <= 1.0' \
 && echo "    d1-decide: /health ok, systemone text + video replied"
}

# embeddings: health + a real embedding (warms the multimodal text path)
check_embeddings() {
  local port reply
  port="$(svc_port embeddings)" && curl -fsS -m 10 "http://localhost:$port/health" >/dev/null \
 && reply="$(post_json "$port" /v1/embeddings '{"input":"warmup","model":"embeddinggemma-2"}')" \
 && echo "    embeddings: /health ok, vector dim $(echo "$reply" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"][0]["embedding"]))')"
}

# reranker: health + a real rerank request (warms the rank head)
check_reranker() {
  local port reply
  port="$(svc_port reranker)" && curl -fsS -m 10 "http://localhost:$port/health" >/dev/null \
 && reply="$(post_json "$port" /v1/rerank '{"query":"termination notice","documents":["The Labour Code requires 30 days written notice.","Corporate tax rates for small enterprises."]}')" \
 && echo "    reranker: /health ok, top score $(echo "$reply" | python3 -c 'import json,sys; print("{:.3f}".format(json.load(sys.stdin)["results"][0]["relevance_score"]))')"
}

# prometheus: its own health route
check_prometheus() {
  local port
  port="$(svc_port prometheus 9090)" && curl -fsS -m 10 "http://localhost:$port/-/healthy" >/dev/null \
 && echo "    prometheus: /-/healthy ok"
}

# grafana: its own health route
check_grafana() {
  local port
  port="$(svc_port grafana 3000)" && curl -fsS -m 10 "http://localhost:$port/api/health" >/dev/null \
 && echo "    grafana: /api/health ok"
}

# gpu-exporter: a fresh textfile sample
check_gpu-exporter() {
  local age
  [ -f data/node-exporter/textfile/gpu.prom ] || return 1
  age=$(( $(date +%s) - $(stat -c %Y data/node-exporter/textfile/gpu.prom) ))
  [ "$age" -lt 60 ] || return 1
  echo "    gpu-exporter: sample ${age}s old"
}

# llm-strata: Strata chat on the host (:9193) — health + a real chat completion
check_llm-strata() {
  local reply
  curl -fsS -m 10 "http://localhost:9193/health" >/dev/null \
  && reply="$(post_json 9193 /v1/chat/completions '{"model":"qwen3.8-flash-next-nvfp4","messages":[{"role":"user","content":"Reply with exactly: OK"}],"max_tokens":128,"temperature":0}')" \
  && echo "    llm-strata: chat replied: $(echo "$reply" | python3 -c 'import json,sys; print(((json.load(sys.stdin)["choices"][0]["message"].get("content")) or "").strip()[:40])')"
}

# image-flux3: a real 512x512 generation (warm ~7s; also warms the diffusion
# pipeline — text encoder, easycache, VAE decode). 16 steps via the documented
# <sd_cpp_extra_args> prompt tag: the OpenAI route ignores top-level sampler
# fields.
check_image-flux3() {
  local port png_bytes
  port="$(svc_port image-flux3)" \
 && png_bytes="$(post_json "$port" /v1/images/generations '{"model":"flux-3-image-klein","prompt":"warmup: a tiny robot watering a bonsai tree <sd_cpp_extra_args>{\"sample_params\":{\"sample_steps\":16}}</sd_cpp_extra_args>","size":"512x512"}' \
      | python3 -c 'import json,sys,base64; print(len(base64.b64decode(json.load(sys.stdin)["data"][0]["b64_json"])))')" \
 && echo "    image-flux3: generated a 512x512 PNG (${png_bytes} bytes)"
}

# whisper-x: health endpoint; a real transcription needs an audio file, so this
# warms the HTTP path only (Whisper loads at startup; the align and diarization
# models load on the first real request)
check_whisper-x() {
  wait_healthy whisper-x 600 \
 && curl -fsS -m 60 "http://localhost:$(svc_port whisper-x 8003)/health" >/dev/null \
 && echo "    whisper-x: /health ok (cuda, whisper-large-v3)"
}

# tts-zonos3: health + a short real synthesis through the OpenAI-compatible
# route (44.1 kHz mono WAV, CPU-only)
check_tts-zonos3() {
  local port voice_id bytes
  port="$(svc_port tts-zonos3 8000)" \
 && curl -fsS -m 30 "http://localhost:$port/v2/health" >/dev/null \
 && voice_id="$(curl -fsS -m 30 "http://localhost:$port/v2/speakers" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(next(s["id"] for s in d["speakers"] if s.get("original_name") == "Imogen_en-British_F_1.wav"))')" \
 && [ -n "$voice_id" ] \
 && bytes="$(curl -fsS -m 300 -H 'Content-Type: application/json' -d "{\"model\":\"zonos3\",\"input\":\"SparkStack warmup.\",\"voice\":\"$voice_id\",\"language\":\"en_gb\",\"response_format\":\"wav\"}" "http://localhost:$port/v1/audio/speech" | python3 -c 'import struct,sys; d=sys.stdin.buffer.read(); assert d[:4] == b"RIFF" and d[8:12] == b"WAVE", "not WAV"; i = d.find(b"fmt "); fmt, ch, rate, br, al, bits = struct.unpack_from("<HHIIHH", d, i + 8); assert (ch, rate, bits) == (1, 44100, 16), (ch, rate, bits); assert len(d) > 44100, len(d); print(len(d))')" \
 && echo "    tts-zonos3: /v2/health ok, synthesized ${bytes} bytes of 44.1 kHz mono 16-bit WAV"
}

# status: gatus dashboard
check_status() {
  local port
  port="$(svc_port status)" && curl -fsS -m 10 "http://localhost:$port/" >/dev/null \
 && echo "    status: dashboard responding on :$port"
}

cmd_test() {
  ensure_docker
  ensure_env
  TEST_SKIPPED=0
  local svc
  for svc in d1-decide embeddings reranker llm-strata image-flux3 whisper-x tts-zonos3 status prometheus grafana gpu-exporter; do
    test_service "$svc" || true
  done
  if [ "$TEST_FAILURES" -gt 0 ]; then
    die "$TEST_FAILURES test(s) failed — check: ./sparkstack.sh logs <service>"
  fi
  log "all tests passed ($TEST_SKIPPED skipped)"
}

# ───────────────────────────── commands ─────────────────────────────
cmd_install() {
  ensure_env
  ensure_uv
  ensure_docker
  prepare_layout
  download_models all
  build
  up
  log "done"
  print_endpoints
  if [ "${1:-}" = "--persist" ]; then
    cmd_persist
  else
    log "start this stack on boot with: ./sparkstack.sh persist"
  fi
}

sparkstack_unit() { # user group home
  local user="$1" group="$2" home="$3"
  cat <<EOF
[Unit]
Description=SparkStack (chat + utility + status)
Wants=network-online.target docker.service
After=network-online.target docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
User=$user
Group=$group
Environment="HOME=$home"
Environment=PATH=/usr/local/bin:/usr/bin:/bin
WorkingDirectory=$ROOT
ExecStart="$ROOT/sparkstack.sh" up
ExecStop="$ROOT/sparkstack.sh" down
TimeoutStartSec=600
TimeoutStopSec=300

[Install]
WantedBy=multi-user.target
EOF
}

cmd_persist() {
  ensure_env
  ensure_docker
  local user group home unit
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
    user="$SUDO_USER"
  else
    user="$(id -un)"
  fi
  group="$(id -gn "$user")"
  home="$(getent passwd "$user" | cut -d: -f6)"
  [ -n "$home" ] || die "cannot determine the home directory for '$user'"
  unit="/etc/systemd/system/sparkstack.service"

  if [ "${1:-}" = "--print" ] || [ "${1:-}" = "--dry-run" ]; then
    sparkstack_unit "$user" "$group" "$home"
    return 0
  fi

  [ -x "$STRATA_BIN" ] || die "strata is not installed — run: ./scripts/strata-install.sh"
  [ -n "${LLM_API_KEY:-}" ] || die "LLM_API_KEY is not set — set it in .env before enabling boot"

  log "installing $unit (runs 'up' as $user on boot)"
  sparkstack_unit "$user" "$group" "$home" | sudo tee "$unit" >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable sparkstack.service
  log "enabled: chat + utility + status will start on boot"
  log "start it now with: sudo systemctl start sparkstack.service"
}

cmd_update() {
  ensure_env
  build
  # Recreate only what was actually running. `llm` is host Strata, so ask its
  # health endpoint rather than the compose profile helper.
  local running=()
  local restart_llm=0
  for p in "${BUILD_PROFILES[@]}" status; do
    if profile_running "$p"; then running+=("$p"); fi
  done
  if strata_running; then restart_llm=1; fi
  if [ ${#running[@]} -gt 0 ]; then up "${running[@]}"; fi
  if [ "$restart_llm" -eq 1 ]; then
    # `up llm` is health-gated and would no-op here, so cycle the host process.
    log "strata: restarting"
    strata_down
    strata_up
  fi
  if [ ${#running[@]} -eq 0 ] && [ "$restart_llm" -eq 0 ]; then
    log "nothing was running; start with: ./sparkstack.sh up"
  fi
}

usage() {
  awk 'NR>1 { if (/^#/) { sub(/^# ?/,""); print } else { exit } }' "$0"
}

main() {
  local cmd="${1:-}"; shift || true
  case "$cmd" in
    install)  cmd_install "$@" ;;
    update)   cmd_update ;;
    prepare)  prepare_layout ;;
    source)   fetch_source ;;
    download) download_models "${1:-all}" ;;
    build)    build ;;
    up)       up "$@" ;;
    persist|enable) cmd_persist "$@" ;;
    down)     down ;;
    status|ps) ps ;;
    server)   print_endpoints ;;
    logs)     logs "$@" ;;
    test)     cmd_test ;;
    ""|-h|--help|help) usage ;;
    *) die "unknown command '$cmd' (try: ./sparkstack.sh help)" ;;
  esac
}

main "$@"
