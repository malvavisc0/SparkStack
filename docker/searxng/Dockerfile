# Pinned to the release verified with this wrapper. `build --pull` still uses
# this tag; override deliberately when validating a newer SearXNG.
FROM docker.io/searxng/searxng:2026.12.12-24d2ed53d@sha256:2c7656ab9a5f6d50783c9345174d126c070de859ac784045b603b90db7effcd0

# SearXNG has no environment override for outgoing.proxies (only
# SEARXNG_SETTINGS_PATH for the file location), so the wrapper renders the
# mounted settings into a writable copy with the egress proxy injected.
COPY --chmod=0755 docker/searxng/entrypoint.sh /usr/local/searxng/sparkstack-entrypoint.sh

ENTRYPOINT ["/usr/local/searxng/sparkstack-entrypoint.sh"]
