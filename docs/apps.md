# Gateway and web UI

The `apps` profile runs the authenticated front door and team UI:

| Service | Port | What it is |
|---|---|---|
| `litellm` | `4000` | LiteLLM OpenAI-compatible gateway with API-key auth, Postgres-backed keys/spend |
| `litellm-db` | internal | Postgres 16 for LiteLLM keys and usage |
| `librechat` | `3080` | LibreChat team chat UI backed by the LiteLLM gateway |
| `librechat-db` | internal | MongoDB 7 for LibreChat users/conversations/files |
| `vectordb` | internal | pgvector Postgres for LibreChat RAG embeddings |
| `rag_api` | internal | LibreChat RAG API (chunk/embed/query via `embeddinggemma-2`) |
| `rag-rerank` | internal | RAG API proxy that reranks `/query` results with `qwen3-reranker` |

Every AI service is reachable through `http://spark:4000` with one gateway key.
TLS is intentionally not configured; keep `:4000`, `:3080` and the direct
919x ports on a trusted LAN. See [security.md](security.md).

## Routing table

| Gateway route | Model / upstream | Notes |
|---|---|---|
| `POST /v1/chat/completions` | `sparkstack-chat`, `qwen4-35b-a3b` | Strata chat + vision (Qwen4-35B-A3B); both names route to the same backend |
| `POST /v1/embeddings` | `embeddinggemma-2` | Apply task prefixes client-side (see embeddings guide) |
| `POST /v1/images/generations` | `sparkstack-image` | OpenAI image generation; prompt, size, n, quality |
| `POST /v1/images/edits` | `sparkstack-image` | OpenAI multipart reference edits |
| `POST /v1/rerank` | `qwen3-reranker` | LiteLLM native rerank (Cohere-style response `results[].index/relevance_score`); `model` is required |
| `POST /v1/audio/speech` | `zonos3` | OpenAI TTS through the TTS adapter; `voice` accepts friendly aliases or speaker ids; default MP3, `wav`/`pcm` available |
| `POST /v1/audio/transcriptions` | `whisper-large-v3` | OpenAI-compatible text-only transcription (no diarization) |
| `GET /v2/speakers` | TTS pass-through | Speaker ids and labels through the TTS adapter |
| `POST /v1/systemone` | decisions pass-through | Exact `/v1/systemone` request/response preserved |
| `POST /stt/transcribe` | WhisperX pass-through | Exact WhisperX `/transcribe` contract (includes speakers/word timings) |
| `POST /sdcpp/v1/img_gen` | native image job submit pass-through | Async image jobs with hires/quality/batch; returns `poll_url` |
| `GET /sdcpp/v1/job?id=...` | native image job poll pass-through | Poll URL returned by the submit route |

`GET /v1/models` lists the model routes (`sparkstack-chat`,
`qwen4-35b-a3b`, `embeddinggemma-2`, `sparkstack-image`,
`qwen3-reranker`, `zonos3`, `whisper-large-v3`). Pass-through routes require a
valid gateway key;
**model allow-lists on virtual keys apply to the model routes**, while any valid
key can use the pass-through routes in this open-source setup.

## Keys: what is what

There is one shared key now: **`LITELLM_MASTER_KEY`** in `.env`. `LLM_API_KEY`
has been removed. `LITELLM_MASTER_KEY` is used everywhere:

- LiteLLM gateway admin key and the key LiteLLM injects when calling Strata
  chat (`:9193`);
- direct Strata chat bearer token (`:9193/v1/chat/completions` and `/metrics`);
- Prometheus scrape token (`data/prometheus/strata_token`);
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
# chat (default model alias qwen4-35b-a3b is on the gateway too)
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
  LiteLLM, with reasoning max by default unless `chat_template_kwargs` disables it.
- **RAG / file search:** `rag_api` + `vectordb` ingest uploaded files with
  `embeddinggemma-2` via LiteLLM and store pgvector chunks under `data/rag-db/`.
  `rag-rerank` sits in front of `/query` and reranks retrieved chunks with
  `qwen3-reranker`, converting relevance to distance for LibreChat. Use the
  file-search attachment flow in chat (or Agents). Embedding requests from the
  RAG API use raw text (no EmbeddingGemma task prefix); re-index if you later
  add prefix handling.
- **Voice:** microphone STT uses the gateway `/v1/audio/transcriptions` route
  (`whisper-large-v3`, text only); read-aloud TTS uses gateway
  `/v1/audio/speech` (`zonos3`, MP3, friendly voice aliases: imogen, rupert,
  liesel, wolfgang, ximena, rodrigo). The Speech tab defaults to external
  engines; the full WhisperX `/stt/transcribe` API still exposes timestamps and
  speaker labels for programmatic clients.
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
`LIBRECHAT_CREDS_IV`) are generated automatically into `.env` when stack commands
load missing or placeholder values. Set `LIBRECHAT_URL=http://<spark-ip>:3080` if
links in LibreChat should use the LAN address.

## Coverage and limits

- Covered through `:4000`: chat, embeddings, images (OpenAI + native async),
  rerank, TTS (speech + speakers), STT (OpenAI text route + native pass-through),
  decisions.
- **Not modelled as first-class LiteLLM models:** decisions and full WhisperX
  `/transcribe` are pass-through routes; image native jobs use two pass-through
  routes; TTS uses the native LiteLLM audio speech handler backed by the
  `tts-api` adapter (which maps friendly aliases and outputs MP3 by default).
- Pass-through routes accept any valid gateway key in this open-source setup;
  per-key model allow-lists only constrain the model routes. Use separate
  keys and keep the direct `919x` ports firewalled if the gateway must be the
  only entry point.
- TLS is intentionally absent; do not expose `:4000`/`:3080` beyond the LAN
  until a TLS terminator/reverse proxy is added.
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
- **Permission denied on LibreChat `/app/logs`** — run `./sparkstack.sh prepare`
  before first start or chown `data/librechat` to 1000:1000.
- **LibreChat shows no model** — check `docker logs sparkstack-librechat-1`,
  LiteLLM health on `:4000`, and `registrationEnabled` in `/api/config`.
