#!/bin/sh
set -eu

# Keep tool definitions lean in the client's context. Not a sandbox.
set -- lightpanda mcp \
    --host 0.0.0.0 \
    --port 9223 \
    --tools goto,markdown,html,links,tree,structuredData,evaluate,click,fill,waitForState,findElement,acceptCookies \
    --block-private-networks \
    --user-agent-suffix SparkStackResearch/1.0 \
    --http-timeout "${LIGHTPANDA_HTTP_TIMEOUT_MS:-30000}"

if [ -n "${SPARKSTACK_OUTBOUND_PROXY:-}" ]; then
    set -- "$@" --http-proxy "${SPARKSTACK_OUTBOUND_PROXY}"
fi

exec "$@"
