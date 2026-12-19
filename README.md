# SparkStack

![SparkStack — a matte-black AI supercomputer glowing teal on a dark desk, projecting vision, image and audio holograms under an amber lamp](docs/sparkstack-banner.jpg)

**Ship intelligence in a 128 GB box — for fun and profit.** A complete private AI
server for the **NVIDIA DGX Spark**. The Spark is the server; everything else on
your LAN — agents, apps, other machines — are its clients:

| Port | Endpoint | Serves | Guide |
|---|---|---|---|
| `:9193` | `POST /v1/chat/completions` | AEON4-35B-A3B chat + vision (uncensored Qwen4 fine-tune) | [chat](docs/chat-api.md) |
| `:9194` | `POST /v1/systemone` | one-shot decisions (text/image/video) | [decisions](docs/decisions-api.md) |
| `:9195` | `POST /v1/embeddings` | text/image/video/audio embeddings | [embeddings](docs/embeddings-api.md) |
| `:9198` | `POST /v1/rerank` | cross-encoder reranking | [reranking](docs/reranking-api.md) |
| `:9196` | `POST /v1/images/generations` | FLUX.3 image generation + editing | [images](docs/image-api.md) |
| `:9191` | `POST /transcribe` | speech-to-text | [speech-to-text](docs/speech-to-text-api.md) |
| `:9192` | `POST /v1/audio/speech` | text-to-speech, 27 voices | [text-to-speech](docs/text-to-speech-api.md) |
| `:9190` | browser | status dashboard | [monitoring](docs/metrics.md) |
| `:9197` | browser | container logs | — |
| `:9199` | browser | Prometheus metrics | [metrics](docs/metrics.md) |
| `:9200` | browser | Grafana dashboards | [metrics](docs/metrics.md) |
| `:4000` | LiteLLM gateway | authenticated one-stop API: chat, embeddings, images, rerank, TTS, STT, decisions | [apps](docs/apps.md) |
| `:3080` | browser | LibreChat team UI (auth + chat + Research web search + 384K context + sandboxed code execution + RAG file search + conversation search + streaming voice + image agents) | [apps](docs/apps.md) |

Prefix any endpoint with your Spark's LAN address. `./sparkstack.sh server`
prints the full map anytime. Set a static DHCP lease so the address never
surprises you.

What you get: **chat with vision, a decision model, a reranker, multimodal
embeddings, image generation, speech-to-text and text-to-speech** behind one LAN
address, plus an API-key gateway (LiteLLM) and a team web UI (LibreChat), with
Prometheus metrics and Grafana dashboards. Your own AI backend with
no API bills, no rate limits and no data leaving your LAN — for private coding
agents, RAG over your own documents and media, local voice assistants, batch
image generation and routing inside agent loops.

**The chat model is the product.** It runs AEON4-35B-A3B-LIBERATED-NVFP4 (an
uncensored Qwen4-35B-A3B MoE fine-tune) in the `aeon4` vLLM container with a
**384K context**, DFlash2 speculative decoding, prefix caching, text/image input
and tool calling — fast long-context prefill and responsive multi-turn agent
chat. Decisions, embeddings and reranking run on llama.cpp; images run FLUX.3
Image Klein NVFP4/BF16 on ComfyUI. Chat, utility, status, audio and apps fit in
the Spark's 128 GB unified memory; audio starts with the ship set, while vision
is a cold profile started on demand.

## Install (on the Spark)

Needs Docker + Compose v2, git and curl, plus ~250 GB free disk (~120 GB of
models — AEON4 NVFP4 + DFlash2 alone are ~69 GB — and the Docker images).
`install` checks the tooling and installs `uv` if needed.

1. Clone and configure:

   ```bash
   git clone https://github.com/malvavisc0/SparkStack.git && cd SparkStack
   cp .env.example .env    # put your Hugging Face token in .env
   ```

   (Token: huggingface.co → Settings → Access Tokens. The single shared
   `LITELLM_MASTER_KEY` and other app secrets are generated automatically into
   `.env` if left as placeholders.)

2. **Accept the FLUX.3 license** with that same account at
   <https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy> — required
   for the image weights, text encoder and VAE in that gated repo. Approval is
   instant; without it `install` fails on the image model download.

3. Install:

   ```bash
   ./sparkstack.sh install
   ```

`install` downloads the models (chat via `scripts/aeon-install.sh`, pinned by
`AEON_IMAGE`/`AEON4_REV`/`DRAFT_REV`; ~36 GB for the other services), builds
the llama.cpp, ComfyUI and ZONOS3-Mini images, pulls the AEON4, LiteLLM/LibreChat
and app images, starts the ship set
including audio (vision stays cold) and prints the endpoint map. Once it finishes, open `http://spark:9190`
— all cards green means healthy. Replace `spark` with the LAN address printed by
`./sparkstack.sh server`. After the first `install` or `up`, run
`./sparkstack.sh test`: it waits for each service to finish loading, then fires a
real request per running endpoint and prints the evidence (cold profiles such as
`vision` are skipped until started). The first request on every service pays
lazy-init costs (CUDA graphs, JIT kernels); `test` absorbs those so real traffic
starts warm.

After install, chat, embeddings, decisions, speech (STT/TTS), status, gateway and
apps are up together; images are the cold profile (`./sparkstack.sh up vision`)
started on demand and shed first under memory pressure. `up` starts the ship set
including audio by default; `down` stops everything.

Containers use restart policies (`unless-stopped`). Enable the boot unit once
(or again after a missed setup) to start the whole ship set explicitly:

```bash
./sparkstack.sh persist
```

`install --persist` does the same during first-time setup, and
`./sparkstack.sh persist --print` shows the unit without installing it.

## Try it

Replace `spark` with your Spark's LAN hostname or IP; `./sparkstack.sh server`
prints it.

```bash
curl http://spark:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "sparkstack-chat",
    "messages": [{"role": "user", "content": "Explain unified memory in one paragraph."}]
  }'
```

Every endpoint has a request guide with curl examples, response shapes, measured
timings and a standard-library Python client: [docs/README.md](docs/README.md).

## Models

~120 GB of weights (including the AEON4 model + DFlash2 drafter), sized for the
128 GB budget. Every service's model and source repository, with the full
license and per-file breakdown, is in [models.md](docs/models.md).

| Service | Models | Footprint | Source |
|---|---|---|---|
| Chat + vision | AEON4-35B-A3B-LIBERATED-NVFP4 + DFlash2 drafter (vLLM, 384K, uncensored Qwen4 fine-tune) | ~69 GB | [AEON4](https://huggingface.co/AEON-7/AEON4-35B-A3B-LIBERATED-NVFP4) · [DFlash2](https://huggingface.co/incoai/Qwen4-35B-A3B-DFlash2) |
| Decisions | d1-2B Q8_0 + mmproj | ~2.0 GB | [d1-2B](https://huggingface.co/LiquidAI/d1-2B-GGUF) |
| Embeddings | EmbeddingGemma 2 Q8_0 + mmproj | ~825 MB | [EmbeddingGemma 2](https://huggingface.co/unsloth/embeddinggemma-2-GGUF) |
| Reranking | Qwen3-Reranker-0.6B Q8_0 | ~610 MB | [Qwen3-Reranker](https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp) |
| Images | FLUX.3 Image Klein NVFP4 (default) + BF16 (quality toggle), Qwen3-VL-4B BF16 text encoder, FLUX.2 VAE (ComfyUI) | ~26 GB | [FLUX.3 Image Klein ComfyUI](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) |
| Hires upscalers | RealESRGAN_x4, 4x-UltraSharp, SeedVR2-3B NVFP4 + VAE | ~2.6 GB | [Real-ESRGAN](https://huggingface.co/ai-forever/Real-ESRGAN) · [UltraSharp](https://huggingface.co/Afizi/4x-UltraSharp.pth) · [SeedVR2](https://huggingface.co/Comfy-Org/SeedVR2) |
| Speech-to-text | Whisper large-v3 + Nemotron 3 Diarization (8 speakers) | ~3 GB + 400 MB CPU sidecar (~0.5 GB RAM) | [Whisper](https://huggingface.co/Systran/faster-whisper-large-v3) · [Nemotron 3](https://huggingface.co/nvidia/Nemotron-3-Diarization) |
| Text-to-speech | ZONOS3-Mini ggml Q4_0/Q8_0 PTQ (streaming MP3) | ~1.1 GB model, ~1.85 GB RAM (CPU-only), ~0.8 s to first audio | [ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini) |

FLUX.3 is gated: accept its terms with the same HF account as `HF_TOKEN`.
Nemotron 3 Diarization is ungated; optional pyannote fallback models are gated
(community-1 separately). WhisperX
downloads language-specific alignment models into `data/whisper-data` on
demand. Alternate ESRGAN upscalers go in
`models/flux3-klein-comfy/upscale_models/`; SeedVR2 files live alongside the
FLUX models.

## Operate

| Command | What it does |
|---|---|
| `./sparkstack.sh up [profiles]` | start services (default: chat + utility + status + audio + apps; `vision` is cold) |
| `./sparkstack.sh down` | stop the stack |
| `./sparkstack.sh test` | wait for loads, fire a real request per running endpoint, print the evidence (cold profiles are skipped) |
| `./sparkstack.sh update` | rebuild images, restart what was running |
| `./sparkstack.sh logs <service>` | follow one service's logs |
| `./sparkstack.sh server` | print the LAN address and endpoint map |
| `./sparkstack.sh eval` | run golden SMB quality/health checks → `data/evals/latest.json` |
| `./sparkstack.sh alerts` | show how to enable Gatus webhook/email alerts |
| `./sparkstack.sh backup [dir]` | back up config, app data and database dumps |

Full command list, profiles, startup and cache behavior, watchdog setup and
troubleshooting: [operations.md](docs/operations.md). To publish only LibreChat
outside the LAN, add `CLOUDFLARE_TUNNEL_TOKEN` and the public `LIBRECHAT_URL` to
`.env`, then start the optional tunnel with
`./sparkstack.sh up apps tunnel` ([apps.md](docs/apps.md#remote-access-optional-cloudflare-tunnel)).

## Security

The LiteLLM gateway (`:4000`) enforces API keys and now fronts every AI
service — chat, embeddings, images, rerank, TTS, STT (via `/stt/transcribe`)
and decisions (via `/v1/systemone`); LibreChat (`:3080`) has local user
accounts. `LITELLM_MASTER_KEY` is the single shared key for gateway admin,
AEON4 chat (`:9193`) and LibreChat; `LLM_API_KEY` was removed. Virtual keys
(`/key/generate`) remain available for per-app least privilege. The other direct
919x services are still reachable on the LAN without authentication, TLS is not
configured yet, Dozzle can
control Docker and Grafana allows anonymous viewing — keep 919x/9200/4000/3080
on a trusted LAN and do not port-forward them. For remote access, the optional
`tunnel` profile publishes LibreChat on its root hostname through a Cloudflare
Tunnel (outbound-only, TLS at Cloudflare's edge) and, only if you enable it,
LiteLLM on a separate API hostname; do not put LiteLLM on the root hostname
because LibreChat owns `/` and `/api/`. See [security.md](docs/security.md)
and [apps.md](docs/apps.md).

## Documentation

- [Service guides](docs/README.md) — per-endpoint request shapes, clients and timings
- [Models and hardware](docs/models.md) — full model table, licenses, footprint and storage
- [Operations](docs/operations.md) — commands, profiles, caches, watchdog, troubleshooting
- [Apps](docs/apps.md) — LiteLLM gateway, API keys and LibreChat
- [Security](docs/security.md) — exposure, authentication and trust boundaries
- [Metrics](docs/metrics.md) — Prometheus, Grafana, node-exporter and the GPU collector

## License

MIT. See [LICENSE](LICENSE).

Chat serving uses AEON-7's `aeon-vllm-ultimate` image and
`AEON4-35B-A3B-LIBERATED-NVFP4` model/recipe — see
<https://github.com/AEON-7/vllm-ultimate-dgx-spark>. Thanks to AEON-7 for the
GB10 vLLM build, DFlash2 recipe and model. The AEON4 model is an uncensored
fine-tune; review the safety considerations before exposing it to untrusted
users.
