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

The ship set is `llm` (Strata chat on the host), `utility`, `status`, `audio`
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

## Startup and caches

- The first `up` starts audio too: WhisperX downloads its model on first start,
  then later starts are faster. ZONOS3-Mini TTS starts in seconds, runs on CPU
  (~1.85 GB RAM, no GPU memory), and has no CUDA graph warmup.
- The first `up llm` loads the Qwen4-35B-A3B model and its engine checks; later
  starts are much faster. The chat service is a host process (Strata profile
  `sparkstack`), not a container: `strata runtime status --profile sparkstack`
  inspects it. It is installed from `models/strata/` as `qwen4-35b-a3b-ud-q4_k_xl`
  (`UD-Q4_K_XL`); LiteLLM serves it under the aliases `qwen4-35b-a3b` and
  `sparkstack-chat`.
- Do not cold-boot two heavy services at once. Concurrent cold loads (for
  example the ComfyUI image service while the chat model loads) can wedge GB10's
  unified memory. Run `up`, then `test`, in that order.
- Qwen4-35B-A3B has much faster prompt prefill than the previous 125B model
  and keeps all experts in the GPU cache; repeated prompts hit the parked
  conversation cache and return in well under a second.
- The Strata terminal, engine and model are pinned by `STRATA_REF` in `.env`
  (release tag or `latest`); `scripts/strata-install.sh` installs or updates
  them and points the `sparkstack` profile at the Qwen4 run config. The
  parked-conversation cache in the unified pool is capped by
  `STRATA_CONVERSATION_CACHE_MIB` (default 4096 MiB; `0` disables parking;
  raise it only with memory headroom). Concurrent chat slots are controlled by
  `STRATA_PARALLEL` (default 2; at the default 384K context two slots take ~9 GiB,
  four slots ~18 GiB; see [chat-api.md](chat-api.md#concurrency-and-cache)). Context
  size is controlled by `STRATA_CONTEXT` (default 393216 with YaRN scaling;
  native trained context is 262144). Benchmark evidence from `strata bench`
  lands in `data/strata-bench-*`.

## Start on boot

Docker containers with a restart policy come back after a reboot, but the host
Strata process does not. Install the boot unit once (or again, if it was missed):

```bash
./sparkstack.sh persist
```

This writes `/etc/systemd/system/sparkstack.service`, runs `./sparkstack.sh up`
as the stack owner on boot (chat + utility + status + audio + apps, plus the
optional `tunnel` profile when `CLOUDFLARE_TUNNEL_TOKEN` is set), and enables
it. It is idempotent; re-run it after enabling the tunnel or changing the token
so the boot unit picks it up; `./sparkstack.sh persist --print` shows the unit
without installing it. Vision stays cold and is not started automatically.

The tuning settings are already persistent: `scripts/strata-install.sh` applies
`STRATA_CONVERSATION_CACHE_MIB` to the Qwen4 run config on every install and
sets the profile's `parallel` from `STRATA_PARALLEL` (default 2). An existing
install that missed a tuning change can re-run `scripts/strata-install.sh` after
stopping chat, or apply it directly with `strata profile set`.

## Watchdog

On unified memory an overrun does not error; it freezes the machine. The chat
model is the memory anchor (~43–48 GB resident); if available memory drops below
3 GiB the watchdog sheds `vision` first, then `audio`, and stops the chat model
last — the small services (utility, status) are left alone.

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
  automatically below 3 GiB available; check `data/watchdog.log`.
- **Chat service will not start** — Strata must be installed first
  (`scripts/strata-install.sh`, pinned by `STRATA_REF`); `strata runtime status
  --profile sparkstack` shows the owned instance. A prompt larger than the
  384K window is rejected with HTTP 400 by design.
- **`download llm` exits 7** — the Strata engine update was skipped because chat
  is loaded. Stop it with `strata runtime stop --profile sparkstack`, then
  re-run; the installer refuses to pair a new model with the old engine.
- **WhisperX speaker labels fail** — check `nemotron-diarizer` health/logs and
  the response's `diarization_backend`. The default Nemotron model is ungated
  and loads from `models/nemotron-diarization/`; if it fails, WhisperX falls
  back to gated
  [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1),
  whose terms must be accepted with the HF account behind `HF_TOKEN`.

## Apps profile: LiteLLM + LibreChat

The `apps` profile adds the authenticated gateway (`litellm`, Postgres
`litellm-db`), the team web UI (`librechat`, MongoDB `librechat-db`), RAG
services (`vectordb` pgvector, `rag_api`, `rag-rerank`) and self-hosted web
search (`searxng`, `web-scraper`). It is
included in the default `up` set and covered by `./sparkstack.sh test`. See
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
