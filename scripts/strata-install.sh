#!/bin/sh
# Install/update the Strata chat stack: terminal, engine, model, serving profile.
#   STRATA_REF=v0.2.33   a release tag (reproducible boxes) — default
#   STRATA_REF=latest    follow upstream releases
# Mirrors the LLAMA_REF/COMFYUI_REF/FLUX3_REF pinning convention: the ref selects what gets fetched.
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
REF="${STRATA_REF:-v0.2.33}"

case "$REF" in
  latest|master) FEED="https://github.com/Niko1221/Strata/releases/latest/download" ;;
  *)             FEED="https://github.com/Niko1221/Strata/releases/download/${REF}" ;;
esac

echo "strata: pin ${REF} (feed: ${FEED})"
export STRATA_FEED="$FEED"           # the terminal installer reads STRATA_FEED
export STRATA_UPDATE_FEED="$FEED"    # `strata update` reads STRATA_UPDATE_FEED
# Discover/install the binary where every other stack script looks for it
# (sparkstack.sh, strata-serve.sh and watchdog.sh honor the same STRATA_BIN).
STRATA_BIN="${STRATA_BIN:-$HOME/.local/bin/strata}"

if [ ! -x "$STRATA_BIN" ]; then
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
# Upstream releases update the Control in the first pass and the engines it
# picks in the second (0.2.33 release notes); a third pass changes nothing.
for _pass in 1 2; do
  if "$STRATA_BIN" update --yes --feed "$FEED"; then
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
done
# Informational only: `strata install` fetches the engine if none is usable yet.
if ! "$STRATA_BIN" components engine; then
  echo "strata: no usable engine reported yet; setup will fetch one" >&2
fi

echo "strata: installing the chat model (Qwen4-35B-A3B UD-Q4_K_XL) into $ROOT/models/strata ..."
CONTEXT="${STRATA_CONTEXT:-393216}"
"$STRATA_BIN" install --family qwen4-35b-a3b --model UD-Q4_K_XL \
  --data-dir "$ROOT/models/strata" --context "$CONTEXT" --vision yes --yes --no-start \
  --feed "$FEED"

# The install root can move with STRATA_INSTALL_DIR/XDG or an existing install;
# ask Strata where it actually wrote the Qwen4 run config.
CONFIG=$("$STRATA_BIN" models list --output json 2>/dev/null | python3 -c '
import json, sys
for model in json.load(sys.stdin).get("models", []):
    path = model.get("source_config", "")
    if path.rsplit("/", 1)[-1] == "strata-qwen4-35b-a3b-ud-q4_k_xl.json":
        print(path)
        break
' 2>/dev/null) || CONFIG=""
[ -n "$CONFIG" ] && [ -f "$CONFIG" ] || {
  echo "strata: install finished but the Qwen4 run config was not found" >&2
  exit 1
}

# Cap the parked conversation cache (the engine otherwise sizes it from free
# RAM). Keep Strata's build-specific model_name: the bare family id is mapped
# to the Compact .strata tier by Strata's build detection, which hides the
# GGUF build and disables MTP/GGUF options at start. LiteLLM maps requests to
# qwen4-35b-a3b and Strata accepts any model field.
CACHE_MIB="${STRATA_CONVERSATION_CACHE_MIB:-4096}"
python3 - "$CONFIG" "$CACHE_MIB" "$CONTEXT" <<'PYEOF'
import json, sys
p = sys.argv[1]
cache_mib = sys.argv[2]
context = int(sys.argv[3])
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

def set_context(args):
    args = replace_flag(args, "--max-context", str(context))
    if context > 262144:
        args = replace_flag(args, "--rope-scaling", "yarn")
        args = replace_flag(args, "--rope-scale", f"{context / 262144:g}")
    else:
        args = replace_flag(args, "--rope-scaling", "")
        args = replace_flag(args, "--rope-scale", "")
    return args

c["args"] = replace_flag(set_context(c.get("args", [])), "--conversation-cache-mib", cache_mib)
if "args_written" in c:
    c["args_written"] = replace_flag(
        set_context(c["args_written"]), "--conversation-cache-mib", cache_mib
    )
json.dump(c, open(p, "w"), indent=1)
PYEOF

echo "strata: ensuring serving profile 'sparkstack' (port 9193, all interfaces)..."
if ! "$STRATA_BIN" profile list 2>/dev/null | grep -q '^sparkstack'; then
  "$STRATA_BIN" profile create sparkstack --from-config "$CONFIG"
fi
"$STRATA_BIN" profile use-config sparkstack --from-config "$CONFIG" --quiet || true
"$STRATA_BIN" profile set sparkstack port=9193 host=0.0.0.0 parallel="${STRATA_PARALLEL:-2}" --quiet || true

# Prometheus scrapes /metrics with this bearer token (644: the container
# reads it as user `nobody`). The private directory keeps other host accounts
# from reading it; data/ is gitignored.
if [ -n "${LITELLM_MASTER_KEY:-}" ]; then
  # If compose started before this file existed, Docker created a directory.
  if [ -d "$ROOT/data/prometheus/strata_token" ]; then
    rm -rf "$ROOT/data/prometheus/strata_token"
  fi
  mkdir -p "$ROOT/data/prometheus"
  chmod 700 "$ROOT/data/prometheus"
  printf '%s' "$LITELLM_MASTER_KEY" > "$ROOT/data/prometheus/strata_token"
  chmod 644 "$ROOT/data/prometheus/strata_token"
fi

echo "strata: done. Serve with: ./sparkstack.sh up llm (or scripts/strata-serve.sh for foreground)"