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
| `./sparkstack.sh up [profiles]` | start services (default: chat + utility + status) |
| `./sparkstack.sh down` | stop the stack |
| `./sparkstack.sh test` | wait for loads, fire a real request per endpoint, print the evidence |
| `./sparkstack.sh status` | what's running |
| `./sparkstack.sh server` | print the LAN address and endpoint map for your clients |
| `./sparkstack.sh logs <service>` | follow one service's logs |
| `./sparkstack.sh update` | rebuild images, restart what was running |
| `./sparkstack.sh download [group]` | re-fetch models: `all` `llm` `image` `utility` `audio` |
| `./sparkstack.sh build` | build the images only |

## Profiles

The ship set is `llm` (Strata chat on the host), `utility` and `status`; `vision`
and `audio` are cold profiles started on demand. The memory budget covers the
ship set. A `tools` profile (on-demand, never in `up`/`down`) provides a
one-shot container with the HF CLI for manual downloads:

```bash
docker compose --profile tools run --rm tools hf download <repo> --local-dir /models/<name>
```

`up` starts the ship set by default; pass profile names to start a subset:

```bash
./sparkstack.sh up              # chat + utility + status (vision/audio are cold)
./sparkstack.sh up llm vision   # individual profiles
```

## Startup and caches

- The first `up audio` is slow: WhisperX downloads its model, then later starts
  are instant. ZONOS3-Mini TTS starts in seconds, runs on CPU (~1.85 GB RAM, no
  GPU memory), and has no CUDA graph warmup.
- The first `up llm` takes ~2 minutes. Strata fills the GPU expert cache
  (~52 GiB) from the mmap'd model files; later starts are much faster. The chat
  service is a host process (Strata profile `sparkstack`), not a container:
  `strata runtime status --profile sparkstack` inspects it.
- Do not cold-boot two heavy services at once. Concurrent cold loads (for
  example TTS restarting while the chat model loads) can wedge GB10's unified
  memory. Run `up`, then `test`, in that order.
- Long prompts prefill at ~2,200 tok/s: a 128K prompt reads in under a minute,
  a full 262K in about 2. Repeated prompts hit the conversation cache and
  return in well under a second.
- The Strata terminal, engine and model are pinned by `STRATA_REF` in `.env`
  (release tag or `latest`); `scripts/strata-install.sh` installs or updates
  them. The parked-conversation cache in the unified pool is capped by
  `STRATA_CONVERSATION_CACHE_MIB` (default 8192 MiB; `0` disables parking).
  The expert cache is capped at `STRATA_EXPERT_CACHE_SLOTS` (default 22000);
  loading all 24,576 experts leaves no headroom for image-generation and TTS
  spikes. The MTP draft vocabulary is `STRATA_DRAFT_VOCAB` (default `en`;
  `latin`, `fr`, `cyrillic`, `arabic`, or `cjk` for other languages). Drafts are
  verified by the target, so the choice affects speed, not answer quality.
  Benchmark evidence from `strata bench` lands in `data/strata-bench-*`.

## Start on boot

Docker containers with a restart policy come back after a reboot, but the host
Strata process does not. Install the boot unit once (or again, if it was missed):

```bash
./sparkstack.sh persist
```

This writes `/etc/systemd/system/sparkstack.service`, runs `./sparkstack.sh up`
as the stack owner on boot (chat + utility + status), and enables it. It is
idempotent; `./sparkstack.sh persist --print` shows the unit without installing
it. Vision and audio stay cold and are not started automatically.

The tuning settings are already persistent: `scripts/strata-install.sh` applies
`STRATA_CONVERSATION_CACHE_MIB`, `STRATA_EXPERT_CACHE_SLOTS`, and
`STRATA_DRAFT_VOCAB` to the run config on every install. An existing install
that missed them can re-run `scripts/strata-install.sh` after stopping chat.

## Watchdog

On unified memory an overrun does not error, it freezes the machine. The chat
model is the memory anchor (~75 GB resident); if available memory drops below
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
- **TTS returns 422** — remove VoiceDesign-era fields (`speed`, `instruct`,
  `response_format: mp3`) and use `wav`/`pcm`; see
  [text-to-speech-api.md](text-to-speech-api.md).
- **A status card is red** — the service is down, or its profile is not started
  (expected for `vision`/`audio` unless you started them).
- **First request is slow on every service** — lazy initialization (CUDA graphs,
  JIT kernels, model load) is paid once. `./sparkstack.sh test` absorbs those so
  real traffic starts warm.
- **Machine feels starved during a 4K image run** — the watchdog stops `vision`
  automatically below 3 GiB available; check `data/watchdog.log`.
- **Chat service will not start** — Strata must be installed first
  (`scripts/strata-install.sh`, pinned by `STRATA_REF`); `strata runtime status
  --profile sparkstack` shows the owned instance. A prompt larger than the
  262K window is rejected with HTTP 400 by design.
- **`download llm` exits 7** — the Strata engine update was skipped because chat
  is loaded. Stop it with `strata runtime stop --profile sparkstack`, then
  re-run; the installer refuses to pair a new model with the old engine.
- **WhisperX speaker labels fail** — accept the gated
  [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1)
  terms with the HF account behind `HF_TOKEN`.
