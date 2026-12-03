#!/bin/sh
# Install/update the Strata chat stack: terminal, engine, model, serving profile.
#   STRATA_REF=v0.2.24   a release tag (reproducible boxes) — default
#   STRATA_REF=latest    follow upstream releases
# Mirrors the LLAMA_REF/SD_REF pinning convention: the ref selects what gets fetched.
#
# Idempotent: safe to re-run; already-downloaded files are skipped. Finishes by
# ensuring the `sparkstack` serving profile exists on :9193 (0.0.0.0) and the
# Prometheus scrape token is in place.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Source .env so quoted values behave the same as in sparkstack.sh (the sed
# parser used before wrote surrounding quotes into the token and feed URL).
if [ -f "$ROOT/.env" ]; then
  set -a
  . "$ROOT/.env"
  set +a
fi
REF="${STRATA_REF:-}"
REF="${REF:-v0.2.24}"

case "$REF" in
  latest|master) FEED="https://github.com/Niko1221/Strata/releases/latest/download" ;;
  *)             FEED="https://github.com/Niko1221/Strata/releases/download/${REF}" ;;
esac

echo "strata: pin ${REF} (feed: ${FEED})"
export STRATA_FEED="$FEED"           # the terminal installer reads STRATA_FEED
export STRATA_UPDATE_FEED="$FEED"    # `strata update` reads STRATA_UPDATE_FEED
BIN_DIR="${STRATA_BIN_DIR:-$HOME/.local/bin}"

if [ ! -x "$BIN_DIR/strata" ]; then
  echo "strata: installing terminal..."
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL --connect-timeout 15 --max-time 120 "$FEED/install.sh" -o "$tmp/install.sh"
  sh "$tmp/install.sh"
fi

echo "strata: updating engine/components for this PC..."
# A loaded model makes `strata update` exit 7 without changing the engine.
# Continuing would install model files from the new feed against the old engine,
# so stop here and ask the user to stop chat first.
if "$BIN_DIR/strata" update --yes --feed "$FEED"; then
  :
else
  rc=$?
  case "$rc" in
    7) echo "strata: engine update skipped while a model is loaded; stop chat and re-run" >&2
       exit "$rc" ;;
    8) echo "strata: engine updated, but a stopped model did not restart" >&2 ;;
    *) exit "$rc" ;;
  esac
fi
# Informational only: `strata install` fetches the engine if none is usable yet.
if ! "$BIN_DIR/strata" components engine; then
  echo "strata: no usable engine reported yet; setup will fetch one" >&2
fi

echo "strata: installing the chat model (Qwen3.8-Flash-Next NVFP4) into $ROOT/models/strata ..."
"$BIN_DIR/strata" install --family nvfp4 --model NVFP4 \
  --data-dir "$ROOT/models/strata" --context 262144 --vision yes --yes --no-start \
  --feed "$FEED"

# The install root can move with STRATA_INSTALL_DIR/XDG or an existing install;
# ask Strata where it actually wrote the NVFP4 run config.
CONFIG=$("$BIN_DIR/strata" models list --output json 2>/dev/null | python3 -c '
import json, sys
for model in json.load(sys.stdin).get("models", []):
    path = model.get("source_config", "")
    if path.rsplit("/", 1)[-1] == "strata-nvfp4-nvfp4.json":
        print(path)
        break
' 2>/dev/null) || CONFIG=""
[ -n "$CONFIG" ] && [ -f "$CONFIG" ] || {
  echo "strata: install finished but the NVFP4 run config was not found" >&2
  exit 1
}

# The setup names the model "<family>-<model>" (qwen3.8-flash-next-nvfp4-nvfp4);
# the served name is qwen3.8-flash-next-nvfp4 — fix it up after every setup run.
# Cap the conversation cache at 8192 MiB (Strata's documented default): Control
# otherwise sizes it from free RAM and can park up to a quarter of the box.
# Cap the expert cache too: all 24,576 experts fit, but that leaves no room for
# image-generation and TTS spikes in the same unified pool.
CACHE_MIB="${STRATA_CONVERSATION_CACHE_MIB:-8192}"
EXPERT_SLOTS="${STRATA_EXPERT_CACHE_SLOTS:-22000}"
python3 - "$CONFIG" "$CACHE_MIB" "$EXPERT_SLOTS" <<'PYEOF'
import json, sys
p = sys.argv[1]
cache_mib = sys.argv[2]
expert_slots = sys.argv[3]
c = json.load(open(p))

def replace_flag(args, flag, value):
    out = []
    i = 0
    while i < len(args):
        if args[i] == flag:
            i += 2
            continue
        out.append(args[i])
        i += 1
    if value != "":
        out += [flag, value]
    return out

c["model_name"] = "qwen3.8-flash-next-nvfp4"
c["args"] = replace_flag(c.get("args", []), "--conversation-cache-mib", cache_mib)
c["args"] = replace_flag(c["args"], "--expert-cache", expert_slots)
if "args_written" in c:
    c["args_written"] = replace_flag(c["args_written"], "--expert-cache", expert_slots)
json.dump(c, open(p, "w"), indent=1)
PYEOF

echo "strata: ensuring serving profile 'sparkstack' (port 9193, all interfaces)..."
if ! "$BIN_DIR/strata" profile list 2>/dev/null | grep -q '^sparkstack'; then
  "$BIN_DIR/strata" profile create sparkstack --from-config "$CONFIG"
fi
"$BIN_DIR/strata" profile set sparkstack port=9193 host=0.0.0.0 --quiet || true

# Prometheus scrapes /metrics with this bearer token (644: the container
# reads it as user `nobody`). The private directory keeps other host accounts
# from reading it; data/ is gitignored.
if [ -n "${LLM_API_KEY:-}" ]; then
  # If compose started before this file existed, Docker created a directory.
  if [ -d "$ROOT/data/prometheus/strata_token" ]; then
    rm -rf "$ROOT/data/prometheus/strata_token"
  fi
  mkdir -p "$ROOT/data/prometheus"
  chmod 700 "$ROOT/data/prometheus"
  printf '%s' "$LLM_API_KEY" > "$ROOT/data/prometheus/strata_token"
  chmod 644 "$ROOT/data/prometheus/strata_token"
fi

echo "strata: done. Serve with: ./sparkstack.sh up llm (or scripts/strata-serve.sh for foreground)"