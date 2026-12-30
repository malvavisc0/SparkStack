# Security

SparkStack is designed for a trusted private network. Treat every port in the
919x block and `:9200` as LAN-only services and do not port-forward them to the
internet.

- **Chat (`:9193`)** is unauthenticated on the LAN, like the other direct 919x
  services: the `spark-cu` engine does not enforce API keys. Key enforcement
  happens at the LiteLLM gateway (`:4000`), which requires
  `LITELLM_MASTER_KEY` (or a virtual key) on every AI route including chat.
  Send untrusted clients through the gateway and firewall the direct port if
  the gateway should be the only entry point. Prometheus scrapes
  `spark-cu:8000/metrics` over the private compose network.
- **Gateway (`:4000`) and web UI (`:3080`)** — LiteLLM enforces API keys
  (master key plus Postgres-backed virtual keys) for all AI routes: chat,
  embeddings, images, rerank, TTS, STT (`/stt/transcribe`), decisions
  (`/v1/systemone`) and native image jobs. Model allow-lists apply to model
  routes; in this open-source setup any valid gateway key can use pass-through
  routes. LibreChat enforces its own user sessions. Both run on plain HTTP on the
  LAN (TLS is not configured yet; the optional `tunnel` profile terminates TLS
  at Cloudflare's edge for LibreChat only). The direct 919x/9200 service and
  dashboard ports remain open to anyone who can reach the host, so the gateway
  does not isolate them until you firewall the direct ports.
- **LibreChat helper services are internal.** TTS streams directly from
  `tts-api:8000` (bypassing LiteLLM so audio is not buffered); RAG, SearXNG,
  the Lightpanda browser, the Docling parser, the page scraper, Meilisearch
  and the code sandbox
  live on the private compose network. The Lightpanda browser sits on its own
  `browser` bridge (clients reach it by static IP; its MCP server rejects
  non-IP Host headers) and runs with `--block-private-networks`, so pages it
  renders cannot fetch internal addresses (including via redirect hops). The
  Docling parser also lives on the `browser` bridge (`docling:8000`); when the
  agent names a document URL its fetcher can reach the public internet and the
  other `browser`-bridge services — it has no private-IP block, so it is
  trusted-LAN tooling like the rest of the stack.
  The page scraper additionally
  validates every URL (and redirect hop on its static path) before fetching.
  The code sandbox runs on the `code` network only (not `sparkstack`) with
  direct internet egress, capped at 8 GiB memory, 4 CPUs and 512 PIDs, as a
  non-root user on a writable root filesystem; `/app` is root-owned so sandbox
  code cannot modify the server. Uploaded/artifact bytes are kept on the
  container's disk under `/tmp` (23 h TTL, cleared when the container is
  recreated) under a 4 GiB total cap. None of these helper ports are
  published on the host.
- **Other direct ports are still unauthenticated.** Decisions, embeddings,
  reranking, images, speech-to-text, text-to-speech and the metrics/status ports remain
  open on the host itself even though every one of them has an authenticated
  route through the LiteLLM gateway. Restrict the direct ports at the firewall/VPN
  if the gateway should be the only entry point.
- **Dozzle (`:9197`)** mounts `docker.sock` and runs with
  `DOZZLE_ENABLE_ACTIONS` and `DOZZLE_ENABLE_SHELL`, so it can start/stop
  containers and `exec` a shell into them from the UI. The `:ro` on the socket
  mount is cosmetic; it does not block API writes. Anyone who can reach Dozzle
  has the same power as root on this host.
- **Prometheus (`:9199`)** has no authentication, and its lifecycle API is
  enabled: anyone who can reach the port can `POST /-/reload` (reload the
  scrape config) and `POST /-/quit` (stop Prometheus, restart policy brings it
  back). `./sparkstack.sh reload` uses the same endpoint. Keep `:9199` on the
  trusted LAN.
- **Grafana (`:9200`)** allows anonymous viewing. The admin password is
  `GRAFANA_ADMIN_PASSWORD` in `.env`, generated automatically with the other
  stack secrets (applied on Grafana's first startup). Restrict network access
  before exposing it beyond the trusted LAN.
- **Gatus (`:9190`)** is a status dashboard with no authentication and no
  control actions.

The safe deployment is a private LAN, a firewall, or a VPN. For remote access,
the supported path is the optional `tunnel` profile: a Cloudflare Tunnel
connector that is outbound-only, shares a dedicated bridge with LibreChat and,
for remote API access, LiteLLM. It publishes `http://librechat:3080` on the root
hostname and, only if you enable it, `http://litellm:4000` on a separate API
hostname. Do not put LiteLLM on the root hostname — LibreChat owns `/` and
`/api/` — and do not add ingress for the 919x ports, Prometheus, Grafana or
Dozzle, and do not port-forward them. If you expose `:4000`, put Cloudflare
Access in front and use per-key limits; TLS for the gateway/UI on the LAN is a
planned add-on, so until then do not expose `:4000` or `:3080` beyond the
trusted LAN without the tunnel.
