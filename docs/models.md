# Models and hardware

SparkStack runs a fixed model set sized for the DGX Spark's 128 GB unified
memory. `./sparkstack.sh install` downloads the weights into `models/`; WhisperX
loads its models lazily into `data/whisper-data`.

## Model stack

| Role | Model | Details | License | Source |
|---|---|---|---|---|
| Chat + vision (`llm`, :9193) | **NemoChonk-Nano-95B-A7B-Preview-Derisked-v2** | 95.2B total / 6.7B active hybrid sparse-attention Shortcut Latent-MoE; served by spark.cu in the `spark-cu` container at 512K context (1M native) with EAGLE-3 speculative decoding, certified streaming top-2048 DSA, native Pixtral vision, reasoning and tool calling; ~60 GB on disk | Mistral 5 Ecosystem Open-Weight License | [malvavisc0/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2](https://huggingface.co/malvavisc0/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2) (from [mistralai/NemoChonk-Nano-95B-A7B-Preview](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview)) |
| Chat EAGLE-3 drafter | **eagle3_v10_crown.safetensors** | 3-tap EAGLE-3 MTP drafter (~220 MB); v12-crown profile | see sidecar repo | [andginja/Mistral-5-Nano-95B-A7B-EAGLE3-3Tap](https://huggingface.co/andginja/Mistral-5-Nano-95B-A7B-EAGLE3-3Tap) |
| Chat serving image | **sparkstack-spark-cu** | Built from [andginja/spark.cu](https://github.com/andginja/spark.cu) (`SPARK_CU_REF`, pinned commit) + CUDA 13 on `sm_121a` | MIT engine | [andginja/spark.cu](https://github.com/andginja/spark.cu) |
| Decisions (`utility`, :9194) | **d1-2B** | 1.9B, Q8_0 + mmproj, ~2.0 GB; single-pass decisions over text, images and video, 32K context with 2K/2K batch, 16 languages | LFM Open License v1.0 | [LiquidAI/d1-2B-GGUF](https://huggingface.co/LiquidAI/d1-2B-GGUF) |
| Embeddings (`utility`, :9195) | **EmbeddingGemma 2** | 744M, Q8_0 + mmproj, ~825 MB; 768-dim joint text/image/video/audio space | Apache-2.0 | [unsloth/embeddinggemma-2-GGUF](https://huggingface.co/unsloth/embeddinggemma-2-GGUF) |
| Reranking (`utility`, :9198) | **Qwen3-Reranker-0.6B** | 0.6B, Q8_0, ~610 MB; cross-encoder query–document scoring | Apache-2.0 | [Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp](https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp) |
| Images (`vision`, :9196) | **FLUX.3 Image Klein NVFP4** (default) + **BF16** option (ComfyUI v0.41.0) | 5.5B diffusion model; NVFP4 ~5.3 GB, BF16 ~11 GB; quality toggle, batch 1–4, text-to-image and multi-reference editing | FLUX.3 license (gated) | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) |
| Image text encoder | **Qwen3-VL-4B** | 4.4B, BF16, ~8.9 GB; conditions FLUX.3 prompts and references | Apache-2.0 (bundled in FLUX.3 repo) | same gated repo |
| Image VAE | **FLUX.2 VAE** | 336 MB `flux2-vae.safetensors`; decodes FLUX.3 latents | FLUX.3 license (gated) | same gated repo |
| Speech-to-text (`audio`, :9191) | **Whisper large-v3-turbo** (default; `WHISPER_MODEL=large-v3` override) | 809M, CTranslate2 `int8_float16`, ~1.6 GB; multilingual ASR with word timings | MIT (Systran) | [mobiuslabsgmbh/faster-whisper-large-v3-turbo](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo) |
| Speaker diarization (`audio`) | **NVIDIA Nemotron 3 Diarization** (default) | 99.2M, ~397 MB safetensors, CPU sidecar, up to 8 speakers, 16 kHz mono; ~0.5 s diarization for a 27 s clip; optional pyannote 3.1 fallback | OpenMDW-1.1 (ungated; commercial use allowed) | [nvidia/Nemotron-3-Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) |
| Text-to-speech (`audio`, :9192) | **ZONOS3-Mini** (ggml PTQ) | 0.8B total / ~100M active; mixed Q4_0-expert/Q8_0-mixer backbone + default keep2 decoder, ~1.1 GB on disk, ~1.85 GB RAM, CPU-only; 27 preset voices, 44.1 kHz mono, 43 languages; streaming MP3 starts in ~0.8 s | Apache-2.0 weights, MIT runtime | [Zyphra/ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini) |
| Hires upscalers | **RealESRGAN_x4** (default), **4x-UltraSharp**, **SeedVR2-3B NVFP4 + VAE** | 64 MB / 67 MB / ~2.5 GB; post-upscale options selected by `hires.upscaler` | BSD-3-Clause / see cards | [Real-ESRGAN](https://huggingface.co/ai-forever/Real-ESRGAN) · [4x-UltraSharp](https://huggingface.co/Afizi/4x-UltraSharp.pth) · [SeedVR2](https://huggingface.co/Comfy-Org/SeedVR2) |

The chat model downloads ~60 GB into
`models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2/` plus the ~220 MB EAGLE-3
drafter into `models/sparkcu/eagle3_v10_crown.safetensors`. It is served by the
`spark-cu` compose container (built from the pinned `SPARK_CU_REF` commit); no host engine is
installed. The Derisked checkpoint is a Domain Weight Modification build of
Mistral's 95B/6.7B-active hybrid model with 1M native context; this stack
serves 512K by default for full-stack memory headroom and re-runs
`./sparkstack.sh eval` after model revisions.

WhisperX downloads language-specific wav2vec2 alignment models into
`data/whisper-data` on demand, so its cache grows with the languages you use
(the current cache is ~13 GB after multilingual testing). The FLUX.3 ComfyUI
repo is gated: accept its terms with the same HF account as `HF_TOKEN`; the
default Nemotron 3 Diarization weights are ungated. Optional pyannote fallback
models are gated; community-1 is separately gated. The default
FLUX.3 quality is NVFP4 (`FLUX3_MODEL_VARIANT=nvfp4`); BF16 is downloaded too
and can be requested per call (`quality: bf16`) or made default with
`FLUX3_MODEL_VARIANT=bf16` (higher detail, ~10.6 s/1 MP vs 7.2 s/1 MP for
NVFP4). Hires upscalers are RealESRGAN_x4, 4x-UltraSharp and SeedVR2-3B;
further ESRGAN files go in `models/flux3-klein-comfy/upscale_models/`. LoRAs
are not loaded by the current ComfyUI workflow.

## Hardware budget

Designed and budgeted for the DGX Spark (GB10, 128 GB unified memory, `sm_121`).
The chat container is the memory anchor: spark.cu loads the 95B model at
~54.4 GiB GPU weights plus ~1.7 GiB Pixtral vision and a 29 GiB
demand-paged KV pool (5,242,880 tokens, ten full 512K slots) at the default
512K context. Prefill hidden buffers scale with prompt length (5× prompt
tokens), so a 244K-token cold prompt brings MemAvailable near earlyoom's 5%
line (~6.2 GiB) with the full utility stack; normal agent prompts stay
comfortably above it. Measured idle MemAvailable with the ship set running
(decision model asleep after idle) is ~25 GiB. Keep context at 512K for 24/7
use. The 384K config
(`SPARK_CU_MAX_SEQ=393216`, `SPARK_CU_KV_TOKENS=1572864`) frees a few GiB of
KV pool; raising above 512K toward the model's 1M limit tightens headroom fast
— stop utility models during max-length prompts if you do.
ComfyUI (FLUX.3 Image Klein NVFP4) is capped at 40 GB; ZONOS3-Mini TTS and the
Nemotron 3 Diarization sidecar run CPU-only. The watchdog described in
[operations.md](operations.md) sheds vision, then audio, then utility, and stops
the chat container last when available memory falls below 10 GiB.

## Storage layout

`models/` holds the weights: `models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2/`
and `models/sparkcu/` (chat model + EAGLE-3 drafter, downloaded by
`scripts/spark-cu-install.sh`) and the service groups below (~36 GB beyond the
chat model). It is git-ignored and includes the
`flux3-klein-comfy/upscale_models/` add-on directory. `data/` holds the
Whisper cache, the Prometheus database, the watchdog log, backups, evals and
the GPU textfile; it is also git-ignored. `config/` holds the dashboards, TTS
voice aliases, ComfyUI model paths and workflow, prompt templates, Prometheus
and Grafana configuration and is committed. `.env` holds your tokens and the
build/model pins (`SPARK_CU_REPO`, `SPARK_CU_REF`, `SPARK_CU_EAGLE3_FILE`, `SPARK_CU_MODEL_REV`, `SPARK_CU_EAGLE3_REV`, `SPARK_CU_MAX_SEQ`, `SPARK_CU_KV_TOKENS`, `LLAMA_REF`,
`COMFYUI_REF`, `FLUX3_REF`, `FLUX3_MODEL_VARIANT`, `ZONOS3_REF`,
`NEMOTRON_DIARIZATION_REF`) and is git-ignored.

## Download groups

```bash
./sparkstack.sh download all      # everything
./sparkstack.sh download llm      # chat: Derisked-v2 model + EAGLE-3 drafter
./sparkstack.sh download image    # FLUX.3 Klein NVFP4 + text encoder + VAE + upscaler
./sparkstack.sh download utility  # decisions, embeddings, reranker
./sparkstack.sh download audio    # ZONOS3-Mini TTS + Nemotron 3 Diarization
```

`download` verifies the files each service references and fails with the missing
paths. Re-running a group only fetches what is absent or changed.

## Evaluated upgrade notes (Dec 2026)

- **Qwen3-ASR-1.7B** prototype on the Spark: 4.7 GB BF16, 30.5 s load, peak
  4.7 GB GPU; 1.2–1.5 s per 7–12 s clip (5–8× real time), accurate English,
  German, Spanish including dates/emails. Not wired into `/transcribe` yet:
  word timestamps need Qwen3-ForcedAligner-0.6B; speaker labels are already
  provided by the default Nemotron 3 Diarization sidecar. Whisper
  large-v3-turbo is the 99-language default.
- **pyannote community-1**: optional fallback, separately gated; the HF gate
  still returned 403 on Dec 16, 2026, so the default is now the ungated
  Nemotron 3 Diarization sidecar. Set `DIARIZATION_BACKEND=pyannote` plus
  `DIARIZATION_MODEL=pyannote/speaker-diarization-community-1` after approval.
- **Qwen3-Reranker-4B Q4_K_M**: A/B on 18 SMB queries tied the 0.6B on NDCG/MRR
  while being ~1.6× slower and ~1.8 GB larger; kept as opt-in via
  `RERANK_MODEL_FILE`.
- **spark.cu + NemoChonk-Nano-95B-A7B-Preview-Derisked-v2** is the active
  chat+vision serving stack. The `spark-cu` container builds from the pinned
  spark.cu commit, serves 512K context with certified streaming top-2048 DSA indexing,
  full-prefix caching, EAGLE-3 speculative decoding (C1 ~90–133 tok/s) and
  fast long-context prefill (≥10.4k tok/s at 244K, ~4.5k tok/s near 512K, 5/5
  needle recall). See
  [chat-api.md](chat-api.md) for settings and benchmarks.
- **Whisper large-v3-turbo** (809M) is the default ASR model (smaller, faster,
  slightly higher WER than large-v3); set `WHISPER_MODEL=large-v3` for
  accuracy-first transcription. See
  [speech-to-text-api.md](speech-to-text-api.md).
