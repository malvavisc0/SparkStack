# Operations

Everything runs through `./sparkstack.sh`. The script is safe to re-run: `up`
only starts what is stopped, `update` rebuilds images and recreates the profiles
that were already running.

## Commands

| Command | What it does |
|---|---|
| `./sparkstack.sh install` | first-time setup: models, images, start, endpoint map |
| `./sparkstack.sh install --persist` | first-time setup, then enable start-on-boot |
| `./sparkstack.sh persist [--print]` | install/enable the start-on-boot systemd unit (`--print` shows it) |
| `./sparkstack.sh up [profiles]` | start services (default: chat + utility + status + audio + apps) |
| `./sparkstack.sh down` | stop the stack |
| `./sparkstack.sh test` | wait for loads, fire a real request per running endpoint, print the evidence (cold profiles are skipped) |
| `./sparkstack.sh status` | what's running |
| `./sparkstack.sh server` | print the LAN address and endpoint map for your clients |
| `./sparkstack.sh logs <service>` | follow one service's logs |
| `./sparkstack.sh update` | rebuild images, restart what was running |
| `./sparkstack.sh download [group]` | re-fetch models: `all` `llm` `image` `utility` `audio` |
| `./sparkstack.sh build` | build the images only |

## Profiles

The ship set is `llm` (AEON4 chat + vision in the `aeon4` container), `utility`, `status`, `audio`
(WhisperX, Nemotron diarization, ZONOS3 TTS) and `apps` (gateway, LibreChat,
web search, RAG and code sandbox); `vision` is the cold profile started on
demand. The optional `tunnel` profile runs a Cloudflare Tunnel connector that
publishes LibreChat only; it is never part of the default set. The memory
budget covers the ship set. A `tools` profile (on-demand, never in `up`/`down`) provides a
one-shot container with the HF CLI for manual downloads:

```bash
docker compose --profile tools run --rm tools hf download <repo> --local-dir /models/<name>
```

`up` starts the ship set by default; pass profile names to start a subset:

```bash
./sparkstack.sh up              # chat + utility + status + audio + apps (vision is cold)
./sparkstack.sh up llm vision   # individual profiles
./sparkstack.sh up apps tunnel  # LibreChat + optional Cloudflare Tunnel
```

`./sparkstack.sh up llm utility status` is the lean **Direct APIs (919x)** set: it
serves the models on their direct 919x ports only. The LiteLLM gateway on `:4000`
belongs to the `apps` profile, so it requires `apps` (for example
`./sparkstack.sh up llm utility status apps`).

## Startup and caches

- The first `up` starts audio too: WhisperX downloads its model on first start,
  then later starts are faster. ZONOS3-Mini TTS starts in seconds, runs on CPU
  (~1.85 GB RAM, no GPU memory), and has no CUDA graph warmup.
- The first `up llm` starts the `aeon4` container and loads
  AEON4-35B-A3B-LIBERATED-NVFP4; the first load takes about 3 minutes. Check it
  with `./sparkstack.sh logs aeon4` or `docker compose --profile llm ps`.
  `scripts/aeon-install.sh` downloads the pinned model and DFlash2 drafter into
  `models/aeon/`; revisions are pinned by `AEON4_REV` and `DRAFT_REV` in `.env`,
  and the serving image by `AEON_IMAGE`. LiteLLM serves the container as
  `sparkstack-chat` and `qwen4-35b-a3b` (direct `:9193` also accepts `aeon4`
  and `qwen4-35b-a3b`).
- Do not cold-boot two heavy services at once. Concurrent cold loads (for
  example the ComfyUI image service while the chat model loads) can wedge GB10's
  unified memory. Run `up`, then `test`, in that order.
- AEON4 runs with `--gpu-memory-utilization 0.45` so the rest of the stack fits
  alongside it: vLLM reserves ~54.7 GiB (30 GiB weights + ~23 GiB KV cache,
  ≈880K tokens, ~2.2x full 384K requests). Do not raise it with the full stack
  resident — when system available memory falls to 5% the host's earlyoom
  SIGTERMs the chat engine mid-generation (`finish_reason=abort` in clients).
  `--max-model-len` is `393216` and
  `--enable-prefix-caching` keeps prompt blocks for multi-turn agent threads;
  a 100K-token first turn prefills in ~20 s and a follow-up with 10K new tokens
  takes ~2.4 s. Change context or memory utilization in the `aeon4` command in
  `docker-compose.yaml`, then run `./sparkstack.sh up llm`.
- Qwen4-35B-A3B native context is 256K; the model config supports up to 1M
  positions, and this stack tests and serves 384K. Spot-check long documents
  for degradation beyond the trained window.

## Start on boot

Docker containers have `restart: unless-stopped`, so they come back after a
reboot. Install the boot unit once (or again, if it was missed) to start the
whole ship set explicitly at boot:

```bash
./sparkstack.sh persist
```

This writes `/etc/systemd/system/sparkstack.service`, runs `./sparkstack.sh up`
as the stack owner on boot (chat + utility + status + audio + apps, plus the
optional `tunnel` profile when `CLOUDFLARE_TUNNEL_TOKEN` is set), and enables
it. It is idempotent; re-run it after enabling the tunnel or changing the token
so the boot unit picks it up; `./sparkstack.sh persist --print` shows the unit
without installing it. Vision stays cold and is not started automatically.

The serving settings live in the `aeon4` service definition in
`docker-compose.yaml` (context, KV utilization, speculative decoding, DFlash2
schedule); edit and recreate the service with `./sparkstack.sh up llm`. Model
and image pins live in `.env` (`AEON4_REV`, `DRAFT_REV`, `AEON_IMAGE`) and are
applied by `scripts/aeon-install.sh` and compose.

## Watchdog

On unified memory an overrun does not error; it freezes the machine. The AEON4
chat container is the memory anchor (reserves ~54.7 GiB at utilization 0.45); if
available memory drops below 10 GiB the watchdog sheds `vision` first, then
`audio`, and stops the chat container last — the small services (utility,
status) are left alone. The 10 GiB threshold is deliberate: the host runs
earlyoom, which SIGTERMs the biggest process (the chat engine) once available
memory reaches 5% (~6.2 GiB), so the watchdog must shed gracefully above that
line. Keep `SPARKSTACK_MIN_MB` (watchdog override) at or above 10240.

One-time setup:

```bash
sudo cp scripts/watchdog.service scripts/watchdog.timer /etc/systemd/system/
echo "SPARKSTACK_DIR=$PWD" | sudo tee /etc/default/sparkstack
sudo systemctl enable --now watchdog.timer
```

The log is written to `data/watchdog.log`.

## Troubleshooting

- **TTS is unreachable or returns 503** — the container is still starting; check
  `curl http://localhost:9192/v2/health` and the status card.
- **TTS returns 400** — `response_format` must be `mp3` (default), `wav` or
  `pcm`; VoiceDesign-era `speed`/`instruct` fields are ignored by the adapter;
  see [text-to-speech-api.md](text-to-speech-api.md).
- **A status card is red** — the service is down, or its profile is not started
  (expected for `vision` unless you started it; audio ships in the default set).
- **First request is slow on every service** — lazy initialization (CUDA graphs,
  JIT kernels, model load) is paid once. `./sparkstack.sh test` absorbs those so
  real traffic starts warm.
- **Machine feels starved during a 4K image run** — the watchdog stops `vision`
  automatically below 10 GiB available; check `data/watchdog.log`.
- **Chat service will not start** — check `./sparkstack.sh logs aeon4`; confirm
  `models/aeon/` contains the pinned model and DFlash2 drafter
  (`./sparkstack.sh download llm` resumes downloads). First start takes about
  3 minutes; prompts larger than 384K are rejected with HTTP 400 by design.
- **Chat is slow on the first turn** — the first load and cold long-context
  prefill are expensive; subsequent turns reuse vLLM's prefix cache. Check
  `docker stats sparkstack-aeon4-1` and Prometheus `vllm:kv_cache_usage_perc`.
- **WhisperX speaker labels fail** — check `nemotron-diarizer` health/logs and
  the response's `diarization_backend`. The default Nemotron model is ungated
  and loads from `models/nemotron-diarization/`; if it fails, WhisperX falls
  back to gated
  [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1),
  whose terms must be accepted with the HF account behind `HF_TOKEN`.

## Apps profile: LiteLLM + LibreChat

The `apps` profile adds the authenticated gateway (`litellm`, Postgres
`litellm-db`), the team web UI (`librechat`, MongoDB `librechat-db`), RAG
services (`vectordb` pgvector, `rag_api`, `rag-rerank`), self-hosted web
search (`searxng`, `lightpanda`, `web-scraper`) and document parsing
(`docling`). It is
included in the default `up` set and covered by `./sparkstack.sh test`. If the
host reaches the internet through a proxy, set `SPARKSTACK_OUTBOUND_PROXY` in
`.env`; it covers every internet-facing tool (see
[apps.md](apps.md#outbound-proxy-and-web-tool-reliability)). See
[apps.md](apps.md) for keys, endpoints, registration, data paths and caveats.
To publish only LibreChat outside the LAN, add the optional `tunnel` profile
(`./sparkstack.sh up apps tunnel`) and follow
[apps.md](apps.md#remote-access-optional-cloudflare-tunnel). The direct 919x
model ports remain open on the LAN; the gateway authenticates only its own
routes and LibreChat authenticates its own users.

## Golden evaluations

`./sparkstack.sh eval` runs `scripts/golden_eval.py` against the live stack and
writes a JSON report to `data/evals/latest.json` (override with `--out`). It is
a fast smoke-eval for SMB-relevant quality, not a substitute for a domain eval:

- chat: two deterministic short answers through the direct chat API, with
  `enable_thinking:false`;
- embeddings: prefixed query/document pairs must score the relevant passage
  above a distractor; raw vs prefixed cosine gaps are reported side by side;
- reranker: the expected top document must rank first;
- TTS: WAV header must be 44.1 kHz mono 16-bit with at least 0.4 s of audio;
- image: a 512×512 NVFP4 PNG generation (skip with `--skip-image`, for example
  while the vision profile is cold);
- gateway: unauthenticated routes return 401; the master key lists the six
  model routes and reaches the decisions, STT, TTS speakers, native image job
  and rerank pass-through checks;
- LibreChat: `/api/config` responds and reports the current registration state.

The cases live in `config/evals/golden.json`. Add your own prompts/documents
there and run the eval before and after model or runtime changes. A non-zero
exit means at least one check failed.

## Backups

```bash
./sparkstack.sh backup              # writes data/backups/sparkstack-backup-<utc>.tar.gz
BACKUP_KEEP=14 ./sparkstack.sh backup /path/to/backups
```

The archive contains `config/`, `docker-compose.yaml`, `env` (the `.env` copy,
mode 600 in the archive), LibreChat uploads/images/data, `pg_dump` archives of
the LiteLLM and RAG vector databases, and a `mongodump` archive of LibreChat
when those **service names** are running. The Meilisearch conversation index is
not archived; LibreChat re-syncs conversations and messages from MongoDB on
startup, so the index rebuilds after a restore. Model weights and
`data/whisper-data` are intentionally excluded — they are large and
reproducible. Archives are chmod 600 because they contain secrets; store them
encrypted/off-box if you copy them.

Restore basics:

```bash
mkdir -p /tmp/restore
tar -xzf sparkstack-backup-YYYYMMDD-HHMMSS.tar.gz -C /tmp/restore
cp -a /tmp/restore/config/. config/
cp -a /tmp/restore/docker-compose.yaml .
cp -a /tmp/restore/env .env
cp -a /tmp/restore/state/librechat/uploads/. data/librechat/uploads/
# LiteLLM: docker compose -p sparkstack exec -T litellm-db psql -U litellm -d litellm < /tmp/restore/state/litellm.sql
# RAG:     docker compose -p sparkstack --profile apps exec -T vectordb psql -U raguser -d ragdb < /tmp/restore/state/rag.sql
# Mongo:   docker compose -p sparkstack exec -T librechat-db mongorestore --archive --db=LibreChat < /tmp/restore/state/librechat-mongo.archive
```

## Alerts

Gatus (`:9190`) is the watchdog dashboard. Alert delivery is opt-in because a
webhook/email destination must be supplied by you:

1. Copy the `alerting:` block from `config/gatus/alerting.example.yaml` into
   `config/gatus/config.yaml` and pick `custom` (Slack/Teams/generic webhook) or
   `email`.
2. Add an `alerts:` entry to the endpoints you want to notify on, for example:
   ```yaml
   alerts:
     - type: custom
       description: "SparkStack health check failed"
       send-on-resolved: true
   ```
   Alerts are configured per endpoint; a provider in `alerting:` alone does not
   enable them.
3. Set `SPARKSTACK_ALERT_WEBHOOK_URL` (or the email variables) in `.env`.
   Compose already passes the `SPARKSTACK_ALERT_*` variables to the `status`
   container; Gatus expands `${VAR}` references at startup.
4. Restart the status profile: `./sparkstack.sh up status`, then verify with
   `./sparkstack.sh test` and the Gatus UI.

`./sparkstack.sh alerts` prints the example path and these steps. Keep
`alerting` out of `config.yaml` until you have a destination, or Gatus will log
failed sends on every status change.
