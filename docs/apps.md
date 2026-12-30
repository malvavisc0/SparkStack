# Gateway and web UI

The `apps` profile runs the authenticated front door and team UI:

| Service | Port | What it is |
|---|---|---|
| `litellm` | `4000` | LiteLLM OpenAI-compatible gateway with API-key auth, Postgres-backed keys/spend |
| `litellm-db` | internal | Postgres 16 for LiteLLM keys and usage |
| `librechat` | `3080` | LibreChat team chat UI backed by the LiteLLM gateway |
| `librechat-db` | internal | MongoDB 7 for LibreChat users/conversations/files |
| `searxng` | internal | Primary self-hosted metasearch for LibreChat web search |
| `ddgs` | internal | Fallback SearXNG-compatible shim: proxies `searxng` first, falls back to pure-Python ddgs backends |
| `lightpanda` | internal | Lightpanda headless-browser MCP server (streamable HTTP on the `browser` network's static IP `10.254.251.10:9223`): rendered page reads (`markdown`), links/structure tools, form interaction |
| `docling` | internal | IBM Docling parser behind the official `docling-mcp` (streamable HTTP on `docling:8000`): model-based PDF/DOCX extraction with tables, layout and OCR |
| `web-scraper` | internal | Firecrawl-compatible page reader that opens and extracts visited URLs (browser-rendered HTML via Lightpanda with a static fallback, PDF up to 20 MB) |
| `meilisearch` | internal | Meilisearch 1.60.1 for full-text conversation/message search (indexed from MongoDB on startup) |
| `code-interpreter` | internal | Full Python 3.12/bash sandbox (data/science/web/media tools: numpy, pandas, scipy, scikit-learn, matplotlib, OpenCV, ffmpeg, ImageMagick, Pandoc, Graphviz, Tesseract, etc.) with artifact upload/download |
| `vectordb` | internal | pgvector Postgres for LibreChat RAG embeddings |
| `rag_api` | internal | LibreChat RAG API (chunk/embed/query via `embeddinggemma-2`) with EmbeddingGemma task prefixes |
| `rag-rerank` | internal | RAG API proxy that reranks `/query` results with `qwen3-reranker` |

Every AI service is reachable through `http://spark:4000` with one gateway key.
TLS is intentionally not configured; keep `:4000`, `:3080` and the direct
919x ports on a trusted LAN. LibreChat can be published on its own through the
optional `tunnel` profile — see
[Remote access](#remote-access-optional-cloudflare-tunnel).

## Routing table

| Gateway route | Model / upstream | Notes |
|---|---|---|
| `POST /v1/chat/completions` | `sparkstack-chat`, `nemochonk-95b-a7b` | spark.cu chat + vision (NemoChonk-Nano-95B-A7B-Preview-Derisked-v2); both names route to the same backend (`spark-cu`) |
| `POST /v1/embeddings` | `embeddinggemma-2` | Apply task prefixes client-side (see embeddings guide) |
| `POST /v1/images/generations` | `sparkstack-image` | OpenAI image generation; prompt, size, n, quality |
| `POST /v1/images/edits` | `sparkstack-image` | OpenAI multipart reference edits |
| `POST /v1/rerank` | `qwen3-reranker` | LiteLLM native rerank (Cohere-style response `results[].index/relevance_score`); `model` is required. Also aliased as `jina-reranker-v2-base-multilingual` for LibreChat web-search reranking |
| `POST /v1/audio/speech` | `zonos3` | OpenAI TTS through the TTS adapter; `voice` accepts friendly aliases or speaker ids; default MP3, `wav`/`pcm` available |
| `POST /v1/audio/transcriptions` | `whisper-large-v3` | OpenAI-compatible text-only transcription (no diarization) |
| `GET /v2/speakers` | TTS pass-through | Speaker ids and labels through the TTS adapter |
| `POST /v1/systemone` | decisions pass-through | Exact `/v1/systemone` request/response preserved |
| `POST /stt/transcribe` | WhisperX pass-through | Exact WhisperX `/transcribe` contract (includes speakers/word timings) |
| `POST /sdcpp/v1/img_gen` | native image job submit pass-through | Async image jobs with hires/quality/batch; returns `poll_url` |
| `GET /sdcpp/v1/job?id=...` | native image job poll pass-through | Poll URL returned by the submit route |

`GET /v1/models` lists the model routes (`sparkstack-chat`,
`nemochonk-95b-a7b`, `embeddinggemma-2`, `sparkstack-image`,
`qwen3-reranker`, `zonos3`, `whisper-large-v3`). Pass-through routes require a
valid gateway key;
**model allow-lists on virtual keys apply to the model routes**, while any valid
key can use the pass-through routes in this open-source setup.

## Keys: what is what

There is one shared key now: **`LITELLM_MASTER_KEY`** in `.env`. `LLM_API_KEY`
has been removed. `LITELLM_MASTER_KEY` is used everywhere:

- LiteLLM gateway admin key and the key LiteLLM injects when calling the
  spark.cu chat container (`:9193`; the container itself does not enforce keys —
  the gateway does, see [security.md](security.md));
- LibreChat server-side key;
- default key for the bundled CLI clients when `SPARKSTACK_API_KEY` is not set.

It is an admin-level credential. If you prefer least-privilege per application,
keep using **virtual keys** (`sk-...` returned by `/key/generate`) for apps and
CLI users: model allow-list, RPM/TPM limits, `max_parallel_requests`, expiry,
spend/usage tracking and independent revocation. `max_budget` only decrements
if the model has a cost configured in `config/litellm/config.yaml`; rate and
parallel limits work without costs.

Create one per app/team:

```bash
LITELLM_MASTER_KEY=$(grep '^LITELLM_MASTER_KEY=' .env | cut -d= -f2-)

curl -s http://spark:4000/key/generate \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "key_alias": "crm-app",
    "models": ["sparkstack-chat", "embeddinggemma-2", "qwen3-reranker"],
    "duration": "30d",
    "rpm_limit": 60,
    "max_parallel_requests": 1,
    "max_budget": 10
  }'
```

Revoke with `POST /key/delete` and `{"keys":["sk-..."]}`. List/inspect keys
through LiteLLM's key API; they live in the `litellm-db` Postgres database and
are included in backups.

## Point every client at one URL

The Python clients support `--api-key` and default to `SPARKSTACK_API_KEY` or,
if unset, `LITELLM_MASTER_KEY` from the environment. With `.env` exported (or
`export LITELLM_MASTER_KEY=...`), the gateway commands work without per-command
keys:

```bash
# chat (default model alias nemochonk-95b-a7b is on the gateway too)
./scripts/chat_client.py --api http://spark:4000 --no-thinking "Reply with OK"

# embeddings
./scripts/embed_client.py --api http://spark:4000 \
  "What causes the northern lights?" \
  --document "Charged particles from the sun cause the northern lights."

# reranker (client sends model=qwen3-reranker)
./scripts/rerank_client.py --api http://spark:4000 \
  "employment notice" "Corporate tax rates are published annually." \
  "The Labour Code requires 30 calendar days written notice before termination."

# decisions pass-through
./scripts/decide_client.py --api http://spark:4000 \
  --state "The customer says the delivery arrived damaged." \
  --questions '{"damaged":{"type":"noul","instructions":"Did the delivery arrive damaged?"}}'

# speech to text (note the /stt prefix)
./scripts/transcribe_client.py clip.wav --api http://spark:4000/stt

# text to speech (speakers + /v1/audio/speech both go through the gateway)
./scripts/tts_client.py --api http://spark:4000 "Hello from the gateway." --out hello.wav

# image generation (native async job route; expansion through the gateway too)
./scripts/flux_client.py generate "a red fox in a snowy forest" \
  --api http://spark:4000 --chat-api http://spark:4000 \
  --chat-api-key "$SPARKSTACK_API_KEY" --upsample-model sparkstack-chat --out fox.png
```

Direct URLs still work when `--api` is omitted; gateway URLs are for
authenticated app traffic. For speech-to-text via the gateway the base URL
needs `/stt` because the public route is `/stt/transcribe`. Native image job
poll URLs returned by `/sdcpp/v1/img_gen` are `/sdcpp/v1/job?id=...`, which the
client follows automatically.

## LibreChat web UI

Config: [`../config/librechat/librechat.yaml`](../config/librechat/librechat.yaml).
The custom endpoint "SparkStack" points at `http://litellm:4000/v1` using
`LITELLM_MASTER_KEY` from the container environment and offers
`sparkstack-chat` as its default model (`fetch: false`, so embedding/image/audio
models do not clutter the chat picker). LibreChat users authenticate with their
own local accounts; they never see a gateway key.

1. Open `http://spark:3080`.
2. Create accounts; registration is enabled (`ALLOW_REGISTRATION=true`) for
   setup. After creating team accounts, set `ALLOW_REGISTRATION=false` in
   `docker-compose.yaml` and recreate the container if the LAN is not fully
   trusted.
3. Pick **SparkStack** as the endpoint; LibreChat signs requests with the
   gateway master key server-side.

### What LibreChat can use now

- **Chat:** the SparkStack custom endpoint talks to `sparkstack-chat` through
  LiteLLM. The parameters panel carries a **Thinking effort** dropdown
  (`low`/`high`/`max`, sent as `reasoning_effort`; default `high`), plus
  `temperature=1.0`, `top_p=1.0`, `min_p=0.005` per Mistral NemoChonk guidance, and
  `chat_template_kwargs` still overrides it for API clients.
  LibreChat's custom endpoint `tokenConfig` and both model presets set
  `maxContextTokens: 524288`; without that override LibreChat falls back to its
  built-in 32K context budget even though spark.cu is configured for 512K.
  Both presets also set `executeCode: true`. Code execution talks to the
  internal `code-interpreter` service (`LIBRECHAT_CODE_BASEURL=http://code-interpreter:8000`):
  Python 3.12 with numpy/pandas/scipy/scikit-learn/matplotlib/OpenCV/pypdf/reportlab/etc., bash/jq, ffmpeg, ImageMagick, Graphviz, Pandoc, Tesseract, poppler, sox and build tools. Container limits are 8 GiB memory, 4 CPUs and 512 PIDs (tune with `CODE_MEM_LIMIT` / `CODE_CPUS`); execution timeout is 1800 s, uploads/artifacts up to 2 GiB each, output up to 1 MiB, and in-memory upload/artifact storage is capped at 4 GiB (`CODE_MAX_STORAGE_MB`). It runs on the `code` network only with direct internet egress, so it reaches LibreChat but not internal `sparkstack` services.
  Scripts write outputs to `/mnt/data`; generated files become chat
  attachments, and uploaded files can be staged into `/mnt/data`. The sandbox
  is stateless per execution and keeps uploaded/artifact bytes in memory for
  23 h (cleared on restart). The old "Code execution is not authorized" error
  came from the default hosted Code API URL; no API key is needed with this
  internal service.
  The model picker has two config presets: **Researcher** (default) and **Chat**,
  both with the SparkStack icon. Both presets pre-enable file search, code execution,
  memory, ask-user-question, background execution, artifacts and live
  tool-intent labels ("Searching the web"), and both carry four conversation
  starters. The research preset can fan sub-questions out to isolated copies
  of itself (`subagents.allowSelf`) and defers the 13 docling tools the
  research flow never names (document authoring, cache introspection) so their
  schemas stay out of every request; `tool_search` keeps them discoverable.
  The research preset is configured in
  `config/librechat/librechat.yaml` with `webSearch: true`, the `lightpanda`
  browser MCP server, the `docling` document-parsing MCP server (model-based
  PDF/DOCX extraction with tables, layout and OCR) and a `promptPrefix` that requires fact-checking,
  inline citations, human-readable prose and no unvisited URLs. The agent uses
  `web_search` (SearXNG + `web-scraper`) to find sources, the lightpanda
  `markdown` tool to open and read a specific URL directly (including links
  supplied by the user), and the docling convert/export tools for PDF
  documents (including arXiv
  paper URLs); the isolated
  code sandbox has internet access and a broad Python/media toolchain; the
  prompt lets the agent use it for code, charts and file/media processing.
  Web search uses the self-hosted `searxng` container as primary with the
  `ddgs` shim as fallback (LibreChat points its `searxng` provider at
  `ddgs:8080`, which proxies SearXNG first, then its own ddgs backends),
  plus `web-scraper` by default, all internal to the `apps` network. The provider
  and scraper are admin-owned in `config/librechat/librechat.yaml`
  (`webSearch.searchProvider: searxng`, `webSearch.scraperProvider: firecrawl`);
  LibreChat has no environment variable for that selection, and per-user UI
  choices cannot override the YAML. To use Tavily instead, set
  `TAVILY_API_KEY` in `.env`, change both keys in the YAML to `tavily`, then
  restart LibreChat (`docker compose --profile apps restart librechat`) so it
  reloads the bind-mounted config. The local pair stays
  available as a fallback when the YAML leaves the selection unset. Scraped
  chunks are reranked with the local `qwen3-reranker` through LiteLLM's
  Cohere-compatible `/v1/rerank` (`webSearch.rerankerType: jina` plus the
  `jina-reranker-v2-base-multilingual` gateway alias); on any rerank failure
  LibreChat falls back to unre-ranked order.
  The `interface` defaults also enable file citations, context usage,
  temporary chats, bookmarks, multi-conversation, saved prompts, memories,
  code UI and pinned `web_search`/`file_search`/`execute_code` tools.
- **Conversation search:** LibreChat's Meilisearch integration (`SEARCH=true`,
  `MEILI_HOST=http://meilisearch:7700`, generated `MEILI_MASTER_KEY`) indexes
  conversations and messages for full-text search. The index is rebuilt/synced
  from MongoDB on LibreChat startup, so it is safe if the `meili_data` volume
  is empty after a restore.
- **RAG / file search:** `rag_api` + `vectordb` ingest uploaded files with
  `embeddinggemma-2` via LiteLLM and store pgvector chunks under `data/rag-db/`.
  The derived `sparkstack-rag-api` image injects EmbeddingGemma search task
  prefixes on both query and document embeddings when
  `RAG_EMBEDDING_PREFIXES=true`; `rag-rerank` sits in front of `/query` and
  reranks retrieved chunks with `qwen3-reranker`, converting relevance to
  distance for LibreChat. Use the file-search attachment flow in chat (or
  Agents). **Re-index any vectors created before this change**: clear the
  pgvector collection (`docker compose --profile apps exec vectordb psql -U raguser -d ragdb -c 'TRUNCATE langchain_pg_embedding;'`)
  and re-upload files.
- **Voice:** microphone STT uses the gateway `/v1/audio/transcriptions` route
  (`whisper-large-v3`, text only, language auto-detected); read-aloud TTS
  calls the streaming adapter directly (`zonos3`, MP3, all 27 friendly voice
  aliases in `config/tts/voices.json` — imogen, rupert, cillian, savannah,
  wyatt, jett, thaddeus, willow, morgana, sakura, liesel, wolfgang, ximena,
  rodrigo and the multilingual gaspard, ginevra, lorenzo, leonor, thiago,
  minjun, seoyeon, haoran, meilin, ananya, arjun, chaitanya, sravya) because
  LiteLLM buffers speech responses. MP3 is
  streamed from the first generated frame (about 0.8 s to first audio), long
  inputs are split at sentence boundaries (`TTS_CHUNK_CHARS`, default 600), and
  playback starts while the rest is still rendering. External API clients can
  still use gateway `/v1/audio/speech`. The Speech tab defaults to external
  engines; the full WhisperX `/stt/transcribe` API exposes timestamps and
  speaker labels using an ungated Nemotron 3 Diarization CPU sidecar (up to 8
  speakers, with optional pyannote fallback) for programmatic clients.
- **Image generation/editing:** LibreChat has `IMAGE_GEN_OAI_*` configured
  against the gateway `sparkstack-image` model (FLUX.3 Klein NVFP4/BF16). Enable
  the **Agents** endpoint, create an agent with the **OpenAI Image Tools**
  toolkit, and ask it to generate or edit images. Plain SparkStack chat does not
  call Flux directly.
- **Reranker/decisions:** reranker is used automatically for LibreChat RAG
  search; reranking and decisions remain available as gateway APIs for apps.
  LibreChat's normal chat endpoint does not invoke decisions.

LibreChat data persists in `data/librechat/`, its MongoDB in
`data/librechat-db/`, and RAG vectors in `data/rag-db/`.

App secrets (`LITELLM_DB_PASSWORD`, `RAG_DB_PASSWORD`, `LITELLM_MASTER_KEY`,
`LIBRECHAT_JWT_SECRET`, `LIBRECHAT_JWT_REFRESH_SECRET`, `LIBRECHAT_CREDS_KEY`,
`LIBRECHAT_CREDS_IV`, `SEARXNG_SECRET`, `WEB_SCRAPER_API_KEY`,
`MEILI_MASTER_KEY`, `GRAFANA_ADMIN_PASSWORD`) are generated automatically into
`.env` when stack commands load missing or placeholder values. Set
`LIBRECHAT_URL=http://<spark-ip>:3080` if links in LibreChat should use the LAN
address. Add optional `TAVILY_API_KEY` yourself if you want the Tavily research
provider.

## Outbound proxy and web-tool reliability

Internet-facing tools have no built-in egress control; they use the container's
direct route. If the host sits behind a proxy, a VPN whose split DNS differs
from the container, or an ISP that intermittently blackholes connections, set
one variable:

```bash
# .env
SPARKSTACK_OUTBOUND_PROXY=http://user:password@proxy.example.com:3128
# Leave SPARKSTACK_OUTBOUND_NO_PROXY unset: the compose default already
# bypasses every internal service and the browser network. If you replace it,
# start from the full value in docker-compose.yaml; a truncated list routes
# internal traffic through the proxy.
```

The value is applied to SearXNG (`outgoing.proxies`), `ddgs` (primp),
Lightpanda (`--http-proxy`), `web-scraper` (httpx), Docling and LibreChat's own
provider calls. `NO_PROXY` keeps every compose service, the `browser` network and
loopback direct, so internal MCP/API traffic never leaves through the proxy.
If the proxy itself runs as a compose service, attach it to both the
`sparkstack` and `browser` networks (Lightpanda and Docling live only on
`browser`); a host or LAN address works for every tool.
`http(s)://` is the best-supported scheme; `socks5h://` works for SearXNG,
Lightpanda and `web-scraper` (DNS at the proxy) but Docling depends on PySocks
and is not guaranteed. Leave the variable empty to stay direct.

Credentials embedded in the URL are visible to `docker inspect` (compose env
and the Lightpanda argv). Use a dedicated proxy account with an allowlist
rather than a shared admin credential. `web-scraper` resolves target hostnames
locally and blocks private/local addresses before fetching. With a proxy,
httpx still sends the hostname to the proxy, which resolves it again; the local
check is a preflight guard, not a guarantee, so keep the proxy's own
destination ACLs. To let the proxy resolve hostnames instead (for split-horizon
DNS the container cannot resolve), set `SCRAPER_PROXY_DNS=true`; literal
private IPs stay blocked, but the proxy alone then enforces destination egress.
Leave it off unless you need that.

Apply proxy, searxng, ddgs and scraper changes with `./sparkstack.sh update`
(rebuilds images and recreates what was running) or, for the apps only,
`./sparkstack.sh build && ./sparkstack.sh up apps`. Compose does not recreate
a container when only a bind-mounted file changes, so after editing
`librechat.yaml` or `settings.yml` restart the affected service:
`docker compose --profile apps restart librechat searxng ddgs`.

Stability measures that apply with or without a proxy:

- `sparkstack.sh test` now performs real `ddgs` and SearXNG queries and a real
  static + browser scrape of `example.com`; `/health` only proves the process
  is up.
- `web-scraper` retries transient failures (connect/read errors, `429`,
  `5xx`) with bounded exponential backoff and `Retry-After`, then falls back
  from Lightpanda to the static fetcher. Failures from both paths are returned
  in the error message instead of being swallowed.
- LibreChat's `searxng` provider points at `searxng:8080`, which uses the
  engines enabled in `config/searxng/settings.yml` (also mirrored in
  `searxngSearchOptions.engines`). The `ddgs` shim is the fallback path: it
  proxies SearXNG first and falls back to its configured `DDGS_BACKENDS` when
  SearXNG returns no results. Tune the fallback with `DDGS_BACKENDS`.
- SearXNG enables the general engines that upstream disables by default
  (`google`, `bing`, `brave`, `qwant`) and keeps the reliable defaults
  (`startpage`, `mojeek`, `dogpile`, `wikipedia`). On an IP where Google,
  Brave and Qwant are blocked, Bing, Startpage, Mojeek and Dogpile still
  answer, so one block cannot empty the result set. The upstream hardcoded
  `google,bing,duckduckgo` set also works on older LibreChat builds, while
  DuckDuckGo is left out of the requested list because it serves CAPTCHAs to
  self-hosted IPs.
- LibreChat pins `webSearch.searchProvider` and `scraperProvider` in YAML; the
  old `LIBRECHAT_WEB_SEARCH_*` environment variables never existed upstream.
- `web-scraper` exposes `/readyz` (cached egress probe; `503` when the
  internet or the proxy is unreachable) and `/metrics` for Prometheus.

## Remote access (optional): Cloudflare Tunnel

The `tunnel` profile runs `cloudflared` as an outbound-only connector, so the
box needs no port-forwarding, public IP or certificate. It is the supported way
to reach a stack service from outside the LAN, and its ingress should point at
LibreChat alone:

1. In the Cloudflare Zero Trust dashboard → **Networks → Tunnels**, create a
   named tunnel and copy its connector token.
2. Add a **public hostname** (e.g. `chat.example.com`) with service
   `HTTP` → `http://librechat:3080`.
3. In `.env`, set `CLOUDFLARE_TUNNEL_TOKEN=<token>` and
   `LIBRECHAT_URL=https://chat.example.com` — LibreChat must know its public
   origin or logins and links redirect to localhost.
4. Start or recreate the pair:

   ```bash
   ./sparkstack.sh up apps tunnel
   ```

`./sparkstack.sh test` reports the connector once it has registered with
Cloudflare's edge, and `./sparkstack.sh server` prints the public URL when
`LIBRECHAT_URL` is https. Docker's `unless-stopped` policy brings the tunnel
back after a plain reboot, but the `persist` boot unit includes it only when
`CLOUDFLARE_TUNNEL_TOKEN` was set when the unit was written: re-run
`./sparkstack.sh persist` after enabling the tunnel so remote access survives
boot. `./sparkstack.sh down` stops it with the stack.

Caveats:

- Registration is enabled by default (`ALLOW_REGISTRATION=true`). Set it to
  `false` in `docker-compose.yaml` after creating accounts, or put Cloudflare
  Access in front of the hostname, before sharing the URL. Do not put LiteLLM
  on the root hostname: LibreChat owns `/` and `/api/`, so a `/api/*` route
  would break LibreChat's own API calls. Use a separate API hostname (or a
  non-colliding path with a rewrite) for `:4000`. Never add tunnel ingress for
  the 919x ports, Grafana (`:9200`) or Dozzle (`:9197`): the 919x ports skip
  the gateway's auth entirely, and Dozzle has root-equivalent Docker control.
- Cloudflare's free plan supports SSE/WebSocket streaming (chat tokens and TTS
  audio) but caps uploads at 100 MB at the edge.
- TLS terminates at Cloudflare; the hop from `cloudflared` to `librechat` stays
  plain HTTP on the private compose network.

## Coverage and limits

- Covered through `:4000`: chat, embeddings, images (OpenAI + native async),
  rerank, TTS (speech + speakers), STT (OpenAI text route + native pass-through),
  decisions. The `apps` profile also includes self-hosted web search/scraping
  for LibreChat (or optional Tavily via env), prefixed RAG embeddings, long-form
  streaming TTS, sandboxed code execution (`code-interpreter`), conversation
  search (`meilisearch`), and the default Research / Chat model presets with
  512K context and full default tool set.
- **Not modelled as first-class LiteLLM models:** decisions and full WhisperX
  `/transcribe` are pass-through routes; image native jobs use two pass-through
  routes; TTS uses the native LiteLLM audio speech handler backed by the
  `tts-api` adapter (which maps friendly aliases and outputs MP3 by default).
- Pass-through routes accept any valid gateway key in this open-source setup;
  per-key model allow-lists only constrain the model routes. Use separate
  keys and keep the direct `919x` ports firewalled if the gateway must be the
  only entry point.
- TLS is intentionally absent; do not expose `:4000`/`:3080` beyond the LAN
  until a TLS terminator/reverse proxy is added. The `tunnel` profile is the
  exception: Cloudflare terminates TLS for the LibreChat hostname and, if
  enabled, a separate LiteLLM API hostname. The hop from `cloudflared` to the
  backend stays plain HTTP on the private compose network.
- LiteLLM records usage/key data in Postgres; the backup script dumps it with
  `pg_dump`. To make spend budgets effectful on local models, configure
  `model_info` per-token costs in `config/litellm/config.yaml`.

## Troubleshooting

- **401 from LiteLLM or chat** — a valid key is required. Sources loaded from
  `.env` (or exported `LITELLM_MASTER_KEY`) work; `LLM_API_KEY` was removed and
  is no longer recognized anywhere. Virtual keys still work for gateway routes.
- **Rerank 400 "Missing required parameter: model"** — include
  `"model": "qwen3-reranker"`; the CLI client does this automatically.
- **TTS 400 invalid model** — use `"model": "zonos3"` and an alias (imogen,
  liesel, ximena, …) or speaker id; `tts_client.py` resolves aliases for you.
  Gateway TTS defaults to MP3; request `"response_format": "wav"` or `"pcm"` for
  raw formats.
- **STT 400 AWS Transcribe error** — the full WhisperX route is
  `/stt/transcribe` through the gateway, not `/transcribe`; use
  `--api http://spark:4000/stt`. OpenAI-style clients should use
  `POST /v1/audio/transcriptions` with model `whisper-large-v3`.
- **LibreChat upload says not supported** — upload files as chat attachments or
  agent file-search resources; RAG requires `vectordb` and `rag_api` healthy.
- **LibreChat redirects to localhost through the tunnel** — `LIBRECHAT_URL`
  still points at localhost; set it to the public https URL and recreate
  LibreChat (`./sparkstack.sh up apps tunnel`).
- **Tunnel hostname returns 502** — `librechat` is not running or the public
  hostname's service is wrong; it must be `HTTP` → `http://librechat:3080` on
  the `sparkstack` network. `docker compose logs cloudflared` shows the
  connector state.
- **Permission denied on LibreChat `/app/logs`** — run `./sparkstack.sh prepare`
  before first start or chown `data/librechat` to 1000:1000.
- **LibreChat shows no model** — check `docker logs sparkstack-librechat-1`,
  LiteLLM health on `:4000`, and `registrationEnabled` in `/api/config`.
- **Web search fails or returns no results** — run `./sparkstack.sh test`:
  it performs a real SearXNG query and a real static + browser scrape, so it
  separates "process up" from "egress broken". Check `searxng` logs for
  `unresponsive_engines` (an engine CAPTCHA/block is normal; every engine
  failing is not): check `ddgs` logs for primary-backend failures and
  `searxng` logs for fallback failures, plus `web-scraper` logs, which name the
  failed stage (`browser:` / `static:`). If the stack is behind a proxy, set
  `SPARKSTACK_OUTBOUND_PROXY` (see
  [Outbound proxy and web-tool reliability](#outbound-proxy-and-web-tool-reliability))
  and confirm `web-scraper`'s `/readyz` (cached egress probe) returns 200.
  The local provider is pinned in `librechat.yaml`
  (`webSearch.searchProvider: searxng`, `scraperProvider: firecrawl`); a stale
  per-user `web_search` row in LibreChat is overridden by YAML. `searxng` uses
  the engines enabled in `config/searxng/settings.yml`; the `ddgs` shim is the
  fallback (it proxies SearXNG first, then `DDGS_BACKENDS`).
  With Tavily, set `TAVILY_API_KEY`, change both YAML keys to `tavily`, then
  recreate LibreChat.
  For a direct URL, the Research preset's lightpanda `markdown`
  tool opens browser-rendered pages and the docling
  tools parse PDF documents (arXiv paper URLs work
  directly, including scanned PDFs via OCR); the code
  sandbox is full-featured with internet access. A
  research answer must cite only URLs the search/fetch tools actually opened.
- **Conversation search is disabled or empty** — verify `meilisearch` is
  healthy (`./sparkstack.sh test`), `SEARCH=true` and `MEILI_HOST` /
  `MEILI_MASTER_KEY` reach LibreChat, then restart LibreChat; it re-syncs the
  MongoDB conversations into Meilisearch on startup.
- **Code execution is unauthorized or fails** — verify `./sparkstack.sh logs
  code-interpreter` and `./sparkstack.sh test`. LibreChat needs
  `LIBRECHAT_CODE_BASEURL=http://code-interpreter:8000` and the `code` Docker
  network. The sandbox includes Python data/science/web/media
  libraries plus ffmpeg, ImageMagick, Graphviz, Pandoc, Tesseract, poppler,
  sox, sqlite3, build tools, etc., with 8 GiB / 4 CPU / 512 PID caps,
  a 1800 s timeout, 2 GiB per-upload/artifact caps, a 4 GiB total in-memory
  storage cap, and internet egress. The old
  "Code execution is not authorized" error came from the default hosted Code
  API URL; the internal sandbox needs no API key.
