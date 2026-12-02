#!/bin/sh
# Launch the Strata Flash-Next OpenAI-compatible server for SparkStack chat (:9193).
# Foreground convenience wrapper; prefer `./sparkstack.sh up llm` for the managed runtime.
set -eu
ROOT="${SPARKSTACK_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
STRATA_BIN="${STRATA_BIN:-$HOME/.local/bin/strata}"

CONFIG="${STRATA_CONFIG:-}"
if [ -z "$CONFIG" ]; then
  # The install root can move with STRATA_INSTALL_DIR/XDG; ask Strata where it
  # actually wrote the NVFP4 run config instead of hardcoding a path.
  CONFIG=$("$STRATA_BIN" models list --output json 2>/dev/null | python3 -c '
import json, sys
for model in json.load(sys.stdin).get("models", []):
    path = model.get("source_config", "")
    if path.rsplit("/", 1)[-1] == "strata-nvfp4-nvfp4.json":
        print(path)
        break
' 2>/dev/null) || CONFIG=""
fi
[ -n "$CONFIG" ] && [ -f "$CONFIG" ] || {
  echo "strata-serve: NVFP4 run config not found (run scripts/strata-install.sh first)" >&2
  exit 1
}

if [ -f "$ROOT/.env" ]; then
  set -a
  . "$ROOT/.env"
  set +a
fi

KEY="${LLM_API_KEY:-}"
if [ -z "$KEY" ]; then
  KEY=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("api_key","") or "")' "$CONFIG" 2>/dev/null || true)
fi
[ -n "$KEY" ] || {
  echo "strata-serve: no API key in LLM_API_KEY or the run config; refusing to serve on 0.0.0.0" >&2
  exit 1
}
export STRATA_API_KEY="$KEY"
exec "$STRATA_BIN" serve --config "$CONFIG" --host 0.0.0.0 --port 9193
