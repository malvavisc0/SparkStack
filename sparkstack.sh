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
#   ./sparkstack.sh download [group] # fetch models via uvx (all|llm|image|utility|audio); llm = NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 chat via scripts/spark-cu-install.sh
#   ./sparkstack.sh source           # OPTIONAL: clone llama.cpp into ./vendor for pinning
#   ./sparkstack.sh build [profiles] # docker compose build (default: all profiles)
#   ./sparkstack.sh reload           # reload Prometheus configuration
#   ./sparkstack.sh server          # print the LAN IP + every endpoint, ready to paste
#   ./sparkstack.sh up [profiles...] # start (default: chat + utility + status + audio + apps; vision is cold)
#   ./sparkstack.sh up apps tunnel   # OPTIONAL public LibreChat via Cloudflare Tunnel (CLOUDFLARE_TUNNEL_TOKEN in .env)
#   ./sparkstack.sh persist [--print] # install/enable start-on-boot for the ship set (--print: show the unit)
#   ./sparkstack.sh down             # stop everything
#   ./sparkstack.sh status           # docker compose ps
#   ./sparkstack.sh logs <service>   # follow logs for a service
#   ./sparkstack.sh test             # functional checks + first-request warmup per service
#   ./sparkstack.sh eval             # golden SMB quality/health checks (data/evals/latest.json)
#   ./sparkstack.sh alerts           # show where the Gatus alerting example lives
#   ./sparkstack.sh backup [dir]     # back up config, apps, databases and user data
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
. "$ROOT/scripts/compose-profiles.sh"

ENV_FILE="$ROOT/.env"
MODELS_DIR="$ROOT/models"
VENDOR_DIR="$ROOT/vendor"

LLAMA_URL="https://github.com/ggml-org/llama.cpp"

# Every profile that has buildable services (so `build` covers them all).
BUILD_PROFILES=(llm vision utility tools audio apps)
# Chat (NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 on spark.cu), utility, status, audio and apps are the ship set.
# Vision is the cold profile — start it on demand (`./sparkstack.sh up vision`).
DEFAULT_UP_PROFILES=(llm utility status audio apps)

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarn:\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

ensure_app_secrets() {
  [ -f "$ENV_FILE" ] || return 0
  python3 - "$ENV_FILE" <<'PY'
import pathlib, secrets, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text()
if not text.strip():
    sys.exit(0)
defaults = {
    "LITELLM_DB_PASSWORD": "change-me",
    "RAG_DB_PASSWORD": "change-me",
    "LITELLM_MASTER_KEY": "sk-sparkstack-change-me",
    "LIBRECHAT_JWT_SECRET": "change-me-to-random-32-bytes-or-more",
    "LIBRECHAT_JWT_REFRESH_SECRET": "change-me-to-random-32-bytes-or-more",
    "LIBRECHAT_CREDS_KEY": "change-me-to-64-hex-characters",
    "LIBRECHAT_CREDS_IV": "change-me-to-32-hex-characters",
    "SEARXNG_SECRET": "change-me",
    "WEB_SCRAPER_API_KEY": "change-me",
    "MEILI_MASTER_KEY": "change-me",
    "GRAFANA_ADMIN_PASSWORD": "change-me",
}
generated = {
    "LITELLM_DB_PASSWORD": lambda: secrets.token_hex(16),
    "RAG_DB_PASSWORD": lambda: secrets.token_hex(16),
    "LITELLM_MASTER_KEY": lambda: "sk-" + secrets.token_hex(24),
    "LIBRECHAT_JWT_SECRET": lambda: secrets.token_hex(32),
    "LIBRECHAT_JWT_REFRESH_SECRET": lambda: secrets.token_hex(32),
    "LIBRECHAT_CREDS_KEY": lambda: secrets.token_hex(32),
    "LIBRECHAT_CREDS_IV": lambda: secrets.token_hex(16),
    "SEARXNG_SECRET": lambda: secrets.token_hex(32),
    "WEB_SCRAPER_API_KEY": lambda: secrets.token_hex(24),
    "MEILI_MASTER_KEY": lambda: secrets.token_hex(32),
    "GRAFANA_ADMIN_PASSWORD": lambda: secrets.token_hex(12),
}
lines = text.splitlines()
found = {}
for index, line in enumerate(lines):
    if "=" in line and not line.lstrip().startswith("#"):
        key, value = line.split("=", 1)
        if key in defaults:
            found[key] = (index, value.strip())
changed = False
for key, placeholder in defaults.items():
    if key in found:
        index, value = found[key]
        if value not in ("", placeholder):
            continue
        lines[index] = f"{key}={generated[key]()}"
    else:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append(f"{key}={generated[key]()}")
    changed = True
if changed:
    path.write_text("\n".join(lines) + "\n")
PY
}

load_env() {
  if [ -f "$ENV_FILE" ]; then
    set -a; . "$ENV_FILE"; set +a
    ensure_app_secrets
    set -a; . "$ENV_FILE"; set +a
  fi
}

# Read one key from .env without loading or rewriting it. Commands like
# `server` must stay side-effect free even with a placeholder or read-only .env.
env_file_value() { # key [default] -> value
  local key="$1" fallback="${2:-}" value=""
  if [ -f "$ENV_FILE" ]; then
    value="$(sed -n "s/^${key}=//p" "$ENV_FILE" | tail -n 1)"
  fi
  printf '%s' "${value:-$fallback}"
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
  case "${LITELLM_MASTER_KEY:-}" in
    ""|sk-sparkstack-change-me) warn "LITELLM_MASTER_KEY is unset or placeholder — it is generated automatically when loading .env";;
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
  log "sources in $VENDOR_DIR (optional — the Docker build clones upstream itself)"
}

# ───────────────────────────── layout ─────────────────────────────
# Everything the stack needs lives inside the project folder. This creates the tree;
# models are downloaded into it by ./sparkstack.sh download (incl. the TTS model) and
# by WhisperX on its first run. config/tts/ holds the TTS voice aliases.
prepare_layout() {
  log "creating folder layout"
  local chat_model_dir
  chat_model_dir="$(basename "$(env_file_value SPARK_CU_MODEL /models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2)")"
  mkdir -p "$ROOT/models/$chat_model_dir" \
            "$ROOT/models/sparkcu" "$ROOT/models/d1-2B" \
            "$ROOT/models/embeddinggemma-2" \
            "$ROOT/models/flux3-klein-comfy/diffusion_models" \
            "$ROOT/models/flux3-klein-comfy/text_encoders" \
            "$ROOT/models/flux3-klein-comfy/vae" \
            "$ROOT/models/flux3-klein-comfy/upscale_models" \
            "$ROOT/models/reranker" "$ROOT/models/tts" \
            "$ROOT/data" "$ROOT/data/node-exporter/textfile" "$ROOT/data/prometheus" \
            "$ROOT/data/litellm-db" "$ROOT/data/librechat-db" \
            "$ROOT/data/librechat/uploads" "$ROOT/data/librechat/images" \
            "$ROOT/data/librechat/logs" "$ROOT/data/librechat/data" \
            "$ROOT/data/backups" "$ROOT/data/evals" "$ROOT/data/rag-db" \
            "$ROOT/config/tts" "$ROOT/config/litellm" "$ROOT/config/librechat"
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
      # Chat + vision: spark.cu on NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 + EAGLE-3 drafter.
      log "chat model (NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 + EAGLE-3) via scripts/spark-cu-install.sh"
      "$ROOT/scripts/spark-cu-install.sh" ;;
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
      local flux_dir="$MODELS_DIR/flux3-klein-comfy"
      dl black-forest-labs/flux-3-image-klein-comfy "$flux_dir" \
         --revision "${FLUX3_REF:-09192d1abae1e57e1a2fcbc5b701cd1d9e2abd51}" \
         diffusion_models/flux3-image-klein-nvfp4.safetensors \
         diffusion_models/flux3-image-klein-bf16.safetensors \
         text_encoders/qwen3vl_4b_bf16.safetensors \
         vae/flux2-vae.safetensors
      dl ai-forever/Real-ESRGAN "$flux_dir/upscale_models" --include 'RealESRGAN_x4.pth'
      dl Afizi/4x-UltraSharp.pth "$flux_dir/upscale_models" 4x-UltraSharp.pth
      dl Comfy-Org/SeedVR2 "$flux_dir" \
         diffusion_models/seedvr2_3b_nvfp4.safetensors \
         vae/seedvr2_ema_vae_fp16.safetensors ;;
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
      dl Zyphra/ZONOS3-Mini "$tts_dir" --include 'gguf/voices/*'
      # Open-weight speaker diarization sidecar (ungated, 8 speakers).
      dl nvidia/Nemotron-3-Diarization "$MODELS_DIR/nemotron-diarization" \
         --revision "${NEMOTRON_DIARIZATION_REF:-52a432672732425e4c19765b9fec9b5810e6f4ba}" \
         --include '*.json' --include 'model.safetensors' --include 'README.md' ;;
  esac
  verify_models "$group"
}

# Every model file the compose services reference — checked against $MODELS_DIR.
verify_models() { # group
  local group="${1:-all}" missing=0 name
  local chat_model_name eagle3_file
  chat_model_name="$(basename "${SPARK_CU_MODEL:-/models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2}")"
  eagle3_file="$(basename "${SPARK_CU_EAGLE3_FILE:-/models/sparkcu/eagle3_v10_crown.safetensors}")"
  local files=()
  case "$group" in
    all|llm)
      files+=(
        "$chat_model_name/params.json"
        "$chat_model_name/tekken.json"
        "$chat_model_name/consolidated.safetensors.index.json"
        "$chat_model_name/consolidated-00001-of-00004.safetensors"
        "$chat_model_name/consolidated-00002-of-00004.safetensors"
        "$chat_model_name/consolidated-00003-of-00004.safetensors"
        "$chat_model_name/consolidated-00004-of-00004.safetensors"
        "sparkcu/$eagle3_file"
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
        flux3-klein-comfy/diffusion_models/flux3-image-klein-nvfp4.safetensors
        flux3-klein-comfy/diffusion_models/flux3-image-klein-bf16.safetensors
        flux3-klein-comfy/text_encoders/qwen3vl_4b_bf16.safetensors
        flux3-klein-comfy/vae/flux2-vae.safetensors
        flux3-klein-comfy/upscale_models/RealESRGAN_x4.pth
        flux3-klein-comfy/upscale_models/4x-UltraSharp.pth
        flux3-klein-comfy/diffusion_models/seedvr2_3b_nvfp4.safetensors
        flux3-klein-comfy/vae/seedvr2_ema_vae_fp16.safetensors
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
        nemotron-diarization/config.json
        nemotron-diarization/processor_config.json
        nemotron-diarization/model.safetensors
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
  local public="" chat_url
  chat_url="$(env_file_value LIBRECHAT_URL)"
  # A public (tunnel) origin is only shown when .env points LibreChat at https.
  if [ -n "$chat_url" ] && [ "${chat_url#https://}" != "$chat_url" ]; then
    public="$(printf '\n  public chat ...... %s  (cloudflared tunnel)' "$chat_url")"
  fi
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
  gateway .......... http://$ip:4000/v1  (LiteLLM, API-key auth)
  web chat ......... http://$ip:3080  (LibreChat)$public
  status page ...... http://$ip:9190
  metrics .......... http://$ip:9199
  dashboards ....... http://$ip:9200
  container logs ... http://$ip:9197
EOF
}

# ───────────────────────────── compose ─────────────────────────────
build() {
  ensure_docker
  local profiles=("$@")
  [ ${#profiles[@]} -eq 0 ] && profiles=("${BUILD_PROFILES[@]}")
  local args=(); for p in "${profiles[@]}"; do args+=(--profile "$p"); done
  # --pull refreshes build base images.
  log "docker compose ${args[*]} build --pull"
  docker compose "${args[@]}" build --pull
}

up() {
  ensure_docker
  local profiles=("$@")
  [ ${#profiles[@]} -eq 0 ] && profiles=("${DEFAULT_UP_PROFILES[@]}")
  prepare_layout
  local want_llm=0 want_tunnel=0 want_audio=0 want_utility=0 p
  local compose_profiles=()
  for p in "${profiles[@]}"; do
    [ "$p" = "llm" ] && want_llm=1
    [ "$p" = "tunnel" ] && want_tunnel=1
    [ "$p" = "audio" ] && want_audio=1
    [ "$p" = "utility" ] && want_utility=1
    compose_profiles+=("$p")
  done
  if [ "$want_llm" = 1 ]; then
    load_env
    verify_models llm
  fi
  # The tunnel is outbound-only and authenticates with a connector token created
  # in the Cloudflare Zero Trust dashboard; validate it before compose starts.
  if [ "$want_tunnel" = 1 ]; then
    load_env
    [ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ] \
      || die "CLOUDFLARE_TUNNEL_TOKEN is not set — create a named tunnel in Cloudflare Zero Trust and add its token to .env"
    case "${LIBRECHAT_URL:-}" in
      ""|http://localhost:*|http://127.*)
        warn "LIBRECHAT_URL is '${LIBRECHAT_URL:-unset}' — set it to the tunnel's public https:// URL or LibreChat logins will redirect to localhost";;
    esac
    local apps_selected=0
    for p in "${compose_profiles[@]}"; do
      [ "$p" = "apps" ] && apps_selected=1
    done
    if [ "$apps_selected" = 0 ] && [ -z "$(docker compose -p sparkstack ps -q --status running librechat 2>/dev/null)" ]; then
      warn "tunnel: LibreChat is not running — start it with: ./sparkstack.sh up apps"
    fi
  fi
  # Internet-facing tools pick up SPARKSTACK_OUTBOUND_PROXY from .env; the
  # authoritative egress check runs inside the containers via `test`.
  local args=(); for p in "${compose_profiles[@]}"; do args+=(--profile "$p"); done
  log "docker compose ${args[*]} up -d --remove-orphans"
  docker compose "${args[@]}" up -d --remove-orphans
  # These were started on purpose; the watchdog must not restart them again.
  watchdog_forget "${profiles[@]}"
  if [ "$want_llm" = 1 ]; then
    log "spark-cu: waiting for chat model health on :9193 (first load ~1 min)"
    wait_healthy spark-cu 600 || warn "spark-cu is still loading — check: ./sparkstack.sh logs spark-cu"
  fi
  if [ "$want_utility" = 1 ]; then
    local svc
    for svc in d1-decide embeddings reranker; do
      wait_healthy "$svc" 120 || warn "$svc is still loading — check: ./sparkstack.sh logs $svc"
    done
  fi
  if [ "$want_audio" = 1 ]; then
    local svc
    log "whisper-x: waiting for STT model warm-up on :9191 (first start ~5 min)"
    wait_healthy whisper-x 900 || warn "whisper-x is still warming — check: ./sparkstack.sh logs whisper-x"
    for svc in tts-zonos3 tts-api; do
      wait_healthy "$svc" 180 || warn "$svc is still warming — check: ./sparkstack.sh logs $svc"
    done
  fi
}

# Every compose profile, so `down` actually stops everything (bare `docker
# compose down` ignores services in non-default profiles).
DOWN_PROFILES=(audio utility status vision tools apps tunnel llm)

down() {
  ensure_docker
  # Compose fail-fast vars (${VAR:?}) must not block an emergency stop when
  # .env is missing or broken, so fall back to inert placeholders.
  local var
  for var in HF_TOKEN LITELLM_DB_PASSWORD LITELLM_MASTER_KEY RAG_DB_PASSWORD \
             MEILI_MASTER_KEY SEARXNG_SECRET WEB_SCRAPER_API_KEY \
             LIBRECHAT_JWT_SECRET LIBRECHAT_JWT_REFRESH_SECRET \
             LIBRECHAT_CREDS_KEY LIBRECHAT_CREDS_IV GRAFANA_ADMIN_PASSWORD; do
    # shellcheck disable=SC2288
    export "$var=${!var:-sparkstack-down}"
  done
  local args=(); for p in "${DOWN_PROFILES[@]}"; do args+=(--profile "$p"); done
  log "docker compose ${args[*]} down --remove-orphans"
  docker compose "${args[@]}" down --remove-orphans
  # Nothing shed by the watchdog should come back on its own after a full stop.
  watchdog_clear
}
ps()      { ensure_docker; docker compose ps; }
logs()    { ensure_docker; [ $# -ge 1 ] || die "usage: ./sparkstack.sh logs <service>"; docker compose logs -f "$@"; }

# ───────────────────────────── tests ─────────────────────────────
# Functional check + warmup per endpoint. The first request on each service
# pays lazy-init costs (CUDA graph capture, first-batch kernels, JIT paths);
# after `test`, real traffic gets warm latencies. Skips services that aren't
# up (start them with: ./sparkstack.sh up [profiles...]).
TEST_FAILURES=0

# The single list of testable services (check_<name> runs the probe).
TEST_SERVICES=(
  d1-decide embeddings reranker spark-cu image-flux3 whisper-x
  nemotron-diarizer tts-api status prometheus grafana gpu-exporter
  litellm librechat meilisearch code-interpreter rag-rerank searxng ddgs lightpanda docling web-scraper
  cloudflared
)

post_json() { # port path json -> prints response body
  local auth=()
  [ -n "${LITELLM_MASTER_KEY:-}" ] && auth=(-H "Authorization: Bearer ${LITELLM_MASTER_KEY}")
  curl -fsS -m 300 -H 'Content-Type: application/json' "${auth[@]}" -d "$3" "http://localhost:$1$2"
}

test_service() { # name  — runs one check; records failure
  local name="$1" known="" svc
  for svc in "${TEST_SERVICES[@]}"; do
    [ "$svc" = "$name" ] && known=1 && break
  done
  [ -n "$known" ] || die "unknown service '$name' (known: ${TEST_SERVICES[*]})"
  if [ "$(compose_ps_status "$name")" != "running" ]; then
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

# spark-cu: chat endpoint (:9193) — health + a real chat completion
check_spark-cu() {
  local reply
  curl -fsS -m 10 "http://localhost:9193/health" >/dev/null \
  && reply="$(post_json 9193 /v1/chat/completions '{"model":"sparkstack-chat","messages":[{"role":"user","content":"Reply with exactly: OK"}],"max_tokens":64,"temperature":0,"chat_template_kwargs":{"enable_thinking":false}}')" \
  && echo "    spark-cu: chat replied: $(echo "$reply" | python3 -c 'import json,sys; print(((json.load(sys.stdin)["choices"][0]["message"].get("content")) or "").strip()[:40])')"
}

# image-flux3: a real 512x512 generation (warm ~5s incl. ComfyUI overhead; also
# warms the diffusion pipeline — text encoder, NVFP4 UNET, VAE decode). 16 steps
# via the documented <sd_cpp_extra_args> prompt tag: the OpenAI route ignores
# top-level sampler fields.
check_image-flux3() {
  local port png_bytes
  port="$(svc_port image-flux3)" \
 && png_bytes="$(post_json "$port" /v1/images/generations '{"model":"flux-3-image-klein","prompt":"warmup: a tiny robot watering a bonsai tree <sd_cpp_extra_args>{\"sample_params\":{\"sample_steps\":16}}</sd_cpp_extra_args>","size":"512x512"}' \
      | python3 -c 'import json,sys,base64; print(len(base64.b64decode(json.load(sys.stdin)["data"][0]["b64_json"])))')" \
 && echo "    image-flux3: generated a 512x512 PNG (${png_bytes} bytes)"
}

# whisper-x: health endpoint; a real transcription needs an audio file, so this
# warms the HTTP path only (Whisper loads and warms at startup; the align and
# diarization models load on the first real request)
check_whisper-x() {
  wait_healthy whisper-x 900 \
 && curl -fsS -m 60 "http://localhost:$(svc_port whisper-x 8003)/health" >/dev/null \
 && echo "    whisper-x: /health ok (cuda, warmed)"
}

# tts-api: health + a short synthesis through the OpenAI-compatible adapter
# (MP3 default, WAV/PCM available; 44.1 kHz CPU-only backend)
check_tts-api() {
  local port bytes
  port="$(svc_port tts-api 8000)" && curl -fsS -m 30 "http://localhost:$port/health" >/dev/null \
 && bytes="$(curl -fsS -m 300 -H 'Content-Type: application/json' -d '{"model":"zonos3","input":"SparkStack warmup.","voice":"imogen","language":"en_gb","response_format":"wav"}' "http://localhost:$port/v1/audio/speech" | python3 -c 'import struct,sys; d=sys.stdin.buffer.read(); assert d[:4] == b"RIFF" and d[8:12] == b"WAVE", "not WAV"; i = d.find(b"fmt "); fmt, ch, rate, br, al, bits = struct.unpack_from("<HHIIHH", d, i + 8); assert (ch, rate, bits) == (1, 44100, 16), (ch, rate, bits); assert len(d) > 44100, len(d); print(len(d))')" \
 && echo "    tts-api: health ok, synthesized ${bytes} bytes of 44.1 kHz mono 16-bit WAV"
}

# status: gatus dashboard
check_status() {
  local port
  port="$(svc_port status)" && curl -fsS -m 10 "http://localhost:$port/" >/dev/null \
 && echo "    status: dashboard responding on :$port"
}

# litellm: gateway health, auth enforcement and model listing
check_litellm() {
  local port code models
  port="$(svc_port litellm 4000)" && curl -fsS -m 10 \
    "http://localhost:$port/health/liveliness" >/dev/null || return 1
  code="$(curl -sS -m 10 -o /dev/null -w '%{http_code}' "http://localhost:$port/v1/models")"
  [ "$code" = "401" ] || return 1
  models="$(curl -fsS -m 10 -H "Authorization: Bearer ${LITELLM_MASTER_KEY:-}" \
    "http://localhost:$port/v1/models")" || return 1
  echo "$models" | python3 -c 'import json,sys; ids={m["id"] for m in json.load(sys.stdin)["data"]}; required={"sparkstack-chat","embeddinggemma-2","sparkstack-image","qwen3-reranker","zonos3","whisper-large-v3"}; assert required <= ids, required - ids' \
 && echo "    litellm: gateway healthy, API key auth enforced, models listed"
}

# librechat: web UI config; report the registration state instead of requiring
# sign-ups to be open (the tunnel guide recommends closing them after setup).
check_librechat() {
  local port state
  port="$(svc_port librechat 3080)" && state="$(curl -fsS -m 10 \
    "http://localhost:$port/api/config" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("appTitle") == "LibreChat"; r=d.get("registrationEnabled"); assert isinstance(r, bool); print("enabled" if r else "disabled")')" \
  && echo "    librechat: web UI responding on :$port, registration $state"
}

check_nemotron-diarizer() {
  docker compose -p sparkstack exec -T nemotron-diarizer python3 -c '
import json, urllib.request
with urllib.request.urlopen("http://localhost:8000/health", timeout=10) as response:
    data = json.load(response)
assert response.status == 200 and data.get("status") == "healthy", data
' && echo "    nemotron-diarizer: health ok (8-speaker diarization)"
}

# rag-rerank: proxy health + upstream RAG API, both internal to the apps network
check_rag-rerank() {
  docker compose -p sparkstack exec -T rag-rerank python3 -c '
import urllib.request
for url in ("http://localhost:8000/health", "http://rag_api:8000/health"):
    with urllib.request.urlopen(url, timeout=10) as response:
        assert response.status == 200, (url, response.status)
' && echo "    rag-rerank: proxy and RAG API healthy"
}

check_meilisearch() {
  docker compose -p sparkstack exec -T meilisearch curl -fsS http://localhost:7700/health | grep -q available \
    && echo "    meilisearch: conversation search healthy"
}

check_code-interpreter() {
  docker compose -p sparkstack exec -T code-interpreter python3 -c '
import json, urllib.request
body = json.dumps({"lang": "py", "code": "import pandas as pd\nprint(6 * 7)"}).encode()
request = urllib.request.Request(
    "http://localhost:8000/exec",
    data=body,
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(request, timeout=30) as response:
    data = json.load(response)
assert data.get("stdout", "").strip() == "42", data
' && echo "    code-interpreter: python/bash sandbox healthy"
}

# Optional egress proxy for internet-facing tools (SPARKSTACK_OUTBOUND_PROXY
# in .env). Read from .env without requiring it to be sourced.
outbound_proxy() {
  printf '%s' "${SPARKSTACK_OUTBOUND_PROXY:-$(env_file_value SPARKSTACK_OUTBOUND_PROXY)}"
}

redact_proxy() { # proxy-url -> scheme://***@host:port (never log credentials)
  local proxy="$1"
  case "$proxy" in
    *://*@*) printf '%s://***@%s' "${proxy%%://*}" "${proxy##*@}" ;;
    *) printf '%s' "$proxy" ;;
  esac
}

# Warn-only host-side probe. A proxy reachable only from the compose network
# (or only after container DNS) still works for the tools; the real checks run
# inside the containers in `test`.
check_egress_proxy() {
  local proxy
  proxy="$(outbound_proxy)"
  [ -n "$proxy" ] || return 0
  # Pass the proxy via the environment, not argv, so credentials do not appear
  # in `ps`; clear inherited bypass settings for this probe.
  if https_proxy="$proxy" no_proxy= NO_PROXY= \
      curl -fsS -m 3 -o /dev/null https://example.com/ 2>/dev/null; then
    log "egress proxy $(redact_proxy "$proxy"): reachable"
    return 0
  fi
  warn "egress proxy $(redact_proxy "$proxy") is not reachable from this host — web tools may still work if only containers can reach it; otherwise fix the address/credentials in .env"
  return 1
}

# searxng: a real JSON query, not just /healthz — an empty engine set is the
# usual cause of "web search returns nothing" while the service looks healthy.
check_searxng() {
  # Direct loopback request with proxies disabled, so a configured egress
  # proxy cannot intercept the health query itself.
  docker compose -p sparkstack exec -T searxng /usr/local/searxng/.venv/bin/python -c '
import json, urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
url = "http://127.0.0.1:8080/search?q=sparkstack+search+test&format=json"
with opener.open(url, timeout=30) as response:
    data = json.load(response)
results = data.get("results") or []
assert results, data.get("unresponsive_engines") or data
print(f"    searxng: live search returned {len(results)} results")
'
}

check_web-scraper() {
  local route=direct
  [ -n "$(outbound_proxy)" ] && route=proxy
  docker compose -p sparkstack exec -T web-scraper python3 -c '
import json, os, urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def scrape(payload):
    request = urllib.request.Request(
        "http://localhost:8000/v2/scrape",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["SCRAPER_API_KEY"],
        },
        method="POST",
    )
    with opener.open(request, timeout=90) as response:
        return json.load(response)

static = scrape({"url": "https://example.com", "timeout": 20000, "force_static": True})
assert static.get("success") is True, static
assert "This domain is for use in documentation examples" in static["data"]["markdown"], static["data"]["markdown"][:300]

browser = scrape({"url": "https://example.com", "timeout": 30000, "require_browser": True})
assert browser.get("success") is True, browser
' && echo "    web-scraper: static + browser scrape ok (${route} egress)"
}

check_ddgs() {
  docker compose -p sparkstack exec -T ddgs python -c '
import json, urllib.request, urllib.parse
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
url = "http://127.0.0.1:8080/search?" + urllib.parse.urlencode({"q": "Python programming language", "format": "json", "max_results": 5})
with opener.open(url, timeout=90) as response:
    data = json.load(response)
results = data.get("results") or []
assert results, data
print(f"    ddgs: live search returned {len(results)} results")
'
}

check_lightpanda() {
  docker compose -p sparkstack exec -T lightpanda bash -c \
    'exec 3<>/dev/tcp/127.0.0.1/9223' \
    && echo "    lightpanda: browser MCP healthy"
}

check_docling() {
  docker compose -p sparkstack exec -T docling python3 -c \
    'import socket; socket.create_connection(("127.0.0.1", 8000), 5)' \
    && echo "    docling: PDF parser MCP healthy"
}

# cloudflared: the connector registered its tunnel with Cloudflare's edge.
# Capture the logs first: grep -q exits at the first match and the resulting
# SIGPIPE would fail the pipeline under set -o pipefail.
check_cloudflared() {
  local logs
  logs="$(docker compose -p sparkstack --profile tunnel logs --tail 200 cloudflared 2>&1)"
  grep -q "Registered tunnel connection" <<<"$logs" \
  && echo "    cloudflared: tunnel registered with the Cloudflare edge"
}

cmd_test() {
  ensure_docker
  ensure_env
  TEST_SKIPPED=0
  local svc
  if [ -n "${SPARKSTACK_OUTBOUND_PROXY:-}" ]; then
    log "egress proxy: $(redact_proxy "$SPARKSTACK_OUTBOUND_PROXY")"
    check_egress_proxy || true
  fi
  for svc in "${TEST_SERVICES[@]}"; do
    test_service "$svc" || true
  done
  if [ "$TEST_FAILURES" -gt 0 ]; then
    die "$TEST_FAILURES test(s) failed — check: ./sparkstack.sh logs <service>"
  fi
  log "all tests passed ($TEST_SKIPPED skipped)"
}

# ───────────────────────────── commands ─────────────────────────────
cmd_eval() {
  ensure_docker
  ensure_env
  mkdir -p "$ROOT/data/evals"
  python3 "$ROOT/scripts/golden_eval.py" "$@"
}

cmd_alerts() {
  log "Gatus alerting example: $ROOT/config/gatus/alerting.example.yaml"
  log "1. Copy the alerting: block into config/gatus/config.yaml"
  log "2. Add 'alerts: [{type: custom}]' (or email) to the endpoints you want to alert on"
  log "3. Set SPARKSTACK_ALERT_WEBHOOK_URL (or SPARKSTACK_ALERT_EMAIL_*) in .env"
  log "4. Restart status: ./sparkstack.sh up status"
}

cmd_backup() {
  bash "$ROOT/scripts/backup.sh" "${1:-$ROOT/data/backups}"
}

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

sparkstack_unit() { # user group home [extra profiles...]
  local user="$1" group="$2" home="$3"
  shift 3
  # `up <profiles>` starts only the listed profiles, so the unit spells out the
  # default set and appends opt-in profiles such as `tunnel`.
  local up_profiles=("${DEFAULT_UP_PROFILES[@]}" "$@")
  cat <<EOF
[Unit]
Description=SparkStack (chat + utility + status + audio + apps)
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
ExecStart="$ROOT/sparkstack.sh" up ${up_profiles[*]}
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
  # Keep the optional tunnel in the boot unit when it is configured; `up`
  # excludes it from the default set so remote access stays opt-in.
  local extra=()
  if [ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]; then
    extra+=(tunnel)
  fi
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
    sparkstack_unit "$user" "$group" "$home" "${extra[@]}"
    return 0
  fi

  [ -n "${LITELLM_MASTER_KEY:-}" ] || die "LITELLM_MASTER_KEY is not set — set it in .env before enabling boot"

  log "installing $unit (runs 'up' as $user on boot)"
  sparkstack_unit "$user" "$group" "$home" "${extra[@]}" | sudo tee "$unit" >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable sparkstack.service
  if [ ${#extra[@]} -gt 0 ]; then
    log "enabled: chat + utility + status + audio + apps + tunnel will start on boot"
  else
    log "enabled: chat + utility + status + audio + apps will start on boot"
  fi
  log "start it now with: sudo systemctl start sparkstack.service"
}

reload_prometheus() {
  local port
  port="$(svc_port prometheus 9090)" || return 1
  curl -fsS -m 10 -X POST "http://localhost:$port/-/reload" >/dev/null
}

cmd_reload() {
  ensure_docker
  if reload_prometheus; then
    log "prometheus configuration reloaded"
  else
    warn "prometheus is not running — start it with: ./sparkstack.sh up status"
    return 1
  fi
}

cmd_update() {
  ensure_env
  ensure_docker
  # Recreate only what was actually running, including the spark-cu chat
  # container, and build only the profiles that need images.
  local running=() buildable=() p bp
  for p in "${BUILD_PROFILES[@]}" status tunnel; do
    if profile_running "$p"; then running+=("$p"); fi
  done
  for p in "${running[@]}"; do
    for bp in "${BUILD_PROFILES[@]}"; do
      if [ "$p" = "$bp" ]; then buildable+=("$p"); fi
    done
  done
  if [ ${#buildable[@]} -gt 0 ]; then
    build "${buildable[@]}"
  else
    log "no buildable profiles running; skipping image build"
  fi
  if [ ${#running[@]} -gt 0 ]; then
    up "${running[@]}"
    if profile_running status; then
      reload_prometheus || warn "prometheus reload failed — restart it with: docker compose --profile status restart prometheus"
    fi
  else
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
    build)    build "$@" ;;
    up)       up "$@" ;;
    reload)   cmd_reload ;;
    persist|enable) cmd_persist "$@" ;;
    down)     down ;;
    status|ps) ps ;;
    server)   print_endpoints ;;
    logs)     logs "$@" ;;
    test)     cmd_test ;;
    eval)     cmd_eval "$@" ;;
    alerts)   cmd_alerts ;;
    backup)   cmd_backup "$@" ;;
    ""|-h|--help|help) usage ;;
    *) die "unknown command '$cmd' (try: ./sparkstack.sh help)" ;;
  esac
}

main "$@"
