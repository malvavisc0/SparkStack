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
| `./sparkstack.sh build [profiles]` | build the images only (default: all profiles) |
| `./sparkstack.sh reload` | reload Prometheus configuration (after editing `config/prometheus/`) |

## Profiles

The ship set is `llm` (spark.cu chat + vision in the `spark-cu` container), `utility`, `status`, `audio`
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
- The first `up llm` starts the `spark-cu` container and loads
  NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 + EAGLE-3; the first load takes about
  31 s. Check it with `./sparkstack.sh logs spark-cu` or
  `docker compose --profile llm ps`. `scripts/spark-cu-install.sh` downloads
  the model and EAGLE-3 drafter into `models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2/`
  and `models/sparkcu/` (revisions pinned by `SPARK_CU_MODEL_REV` and
  `SPARK_CU_EAGLE3_REV`); the image is built from
  `SPARK_CU_REPO`/`SPARK_CU_REF` (`https://github.com/andginja/spark.cu.git`,
  pinned commit by default) at `docker compose build` time. LiteLLM serves the
  container as `sparkstack-chat` and the alias `nemochonk-95b-a7b` (the
  direct `:9193` serves `sparkstack-chat`).
- Do not cold-boot two heavy services at once. Concurrent cold loads (for
  example the ComfyUI image service while the chat model loads) can wedge GB10's
  unified memory. Run `up`, then `test`, in that order.
-   `spark-cu` runs `v12-crown` with `--max-seq 524288` (512K) and
  `--kv-tokens 5242880` (~29 GiB KV pool, 10 full 512K slots, full-prefix
  snapshots via `pool/10 == max_seq`). The model itself supports 1M positions,
  but 512K is the safe full-stack default: the 95B weights use ~54.4 GiB
  (plus ~1.7 GiB Pixtral vision), prefill
  hidden buffers reserve 5× prompt tokens, and the host earlyoom
  SIGTERMs the biggest process once available memory reaches 5% (~6.2 GiB).
  A 244K-token cold prompt takes ~24 s (~10.4k tok/s); typical agent prompts
  prefill at ~11k tok/s and warm prefix hits return in ~0.1–0.2 s. Override
  context/KV in `.env` with `SPARK_CU_MAX_SEQ` / `SPARK_CU_KV_TOKENS` (the
  384K config needs `393216` / `1572864` and frees a few GiB of KV pool;
  raising above 512K tightens headroom fast — keep utility models off during
  max-length prompts). Change the other flags in the `spark-cu`
  service command in `docker-compose.yaml`, then run `./sparkstack.sh up llm`.
- NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 is a 95.2B total / 6.7B active
  hybrid linear/sparse-attention Shortcut Latent-MoE model with 1M native
  context and native Pixtral vision. Spot-check long documents beyond 512K
  before raising `SPARK_CU_MAX_SEQ`.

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

The serving settings live in the `spark-cu` service definition in
`docker-compose.yaml` (context, KV pool, MTP, EAGLE-3 drafter); edit and
recreate the service with `./sparkstack.sh up llm`. Build/model pins live in
`.env` (`SPARK_CU_REPO`, `SPARK_CU_REF`, `SPARK_CU_EAGLE3_FILE`,
`SPARK_CU_MODEL_REV`, `SPARK_CU_EAGLE3_REV`, `SPARK_CU_MAX_SEQ`,
`SPARK_CU_KV_TOKENS`) and are applied by
`scripts/spark-cu-install.sh` and compose.

## Watchdog

On unified memory an overrun does not error; it freezes the machine. The
spark.cu chat container is the memory anchor (~54.4 GiB weights + ~1.7 GiB
vision + KV/hidden buffers); if available memory drops below 10 GiB the watchdog sheds `vision`
first, then `audio`, then utility services one at a time in the order
`d1-decide` → `embeddings` → `reranker`, and stops the chat container last.
Status is left alone. The 10 GiB threshold is deliberate: the host runs earlyoom,
which SIGTERMs the biggest process once available memory reaches 5% (~6.2 GiB),
so the watchdog must shed gracefully above that line. Keep
`SPARKSTACK_MIN_MB` (watchdog override) at or above 10240. Note that
`spark.cu` retains 5× hidden buffers after a long prompt; restarting `spark-cu`
reclaims them if a 384K/512K experiment leaves memory tight.

Shed services come back on their own. The watchdog remembers every profile or
utility service it stopped (`data/watchdog.shed`) and, once available memory has
stayed at or above 20 GiB (`SPARKSTACK_RESUME_MB`) for 5 minutes, restarts them
one per run, most recently shed first — so the chat model returns before audio
and vision. A dip below 20 GiB restarts the 5-minute wait. Each restart needs that
headroom again, so a profile shed repeatedly comes back only when memory really
recovers. `./sparkstack.sh down` forgets the list, and `./sparkstack.sh up`
drops the profiles it starts, so nothing stopped on purpose is restarted.
Profiles stopped with `docker compose ... stop` directly are not tracked and
must be started by hand.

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
- **Chat service will not start** — check `./sparkstack.sh logs spark-cu`; confirm
  `models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2/` and
  `models/sparkcu/eagle3_v10_crown.safetensors` exist
  (`./sparkstack.sh download llm` resumes downloads). First start takes about
  31 s; prompts larger than 512K are rejected with HTTP 400 by design unless
  `SPARK_CU_MAX_SEQ` is raised.
- **Chat is slow on the first turn** — the first load and cold long-context
  prefill are expensive; subsequent turns reuse spark.cu's full-prefix cache.
  Check `docker stats sparkstack-spark-cu-1` and Prometheus
  `spark_cu_kv_pool_used_tokens` / `spark_cu_kv_pool_total_tokens`.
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
