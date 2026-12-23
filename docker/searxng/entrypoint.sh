#!/bin/sh
set -eu

settings=/etc/searxng/settings.yml
rendered_dir=/tmp/sparkstack-searxng
rendered=$rendered_dir/settings.yml

if [ -n "${SPARKSTACK_OUTBOUND_PROXY:-}" ]; then
    mkdir -p "$rendered_dir"
    if /usr/local/searxng/.venv/bin/python - "$settings" "$rendered" <<'PY'
import os
import sys

import yaml

source, target = sys.argv[1], sys.argv[2]
with open(source, encoding="utf-8") as handle:
    settings = yaml.safe_load(handle) or {}

outgoing = settings.setdefault("outgoing", {})
outgoing["proxies"] = {"all://": [os.environ["SPARKSTACK_OUTBOUND_PROXY"]]}
# Headroom for the proxy hop; engine timeouts stay bounded by
# outgoing.max_request_timeout and the LibreChat client timeout.
outgoing.setdefault("extra_proxy_timeout", 10)

with open(target, "w", encoding="utf-8") as handle:
    yaml.safe_dump(settings, handle, sort_keys=False)
PY
    then
        # A folder here means "settings.yml plus any auxiliary config in it".
        # The mounted /etc/searxng copy stays untouched and remains the input.
        SEARXNG_SETTINGS_PATH=$rendered_dir
        export SEARXNG_SETTINGS_PATH
    else
        echo "sparkstack: could not render proxy settings; refusing to start without the configured proxy" >&2
        exit 1
    fi
fi

exec /usr/local/searxng/entrypoint.sh "$@"
