# Models and hardware

SparkStack runs a fixed model set sized for the DGX Spark's 128 GB unified
memory. `./sparkstack.sh install` downloads the weights into `models/`; WhisperX
loads its models lazily into `data/whisper-data`.

## Model stack

| Role | Model | Details | License | Source |
|---|---|---|---|---|
| Chat + vision (`llm`, :9193) | **Qwen3.8-Flash-Next** (NVFP4 GPTQ) | 125B MoE, 6B active, ~68 GB resident; 262K context, text + image, reasoning and tool calling; served by Strata with MTP drafting | Qwen Community 1.0 | [Maximilian228/Qwen3.8-Flash-Next-NVFP4-GPTQ-Strata](https://huggingface.co/Maximilian228/Qwen3.8-Flash-Next-NVFP4-GPTQ-Strata) (from [Qwen/Qwen3.8-Flash-Next](https://huggingface.co/Qwen/Qwen3.8-Flash-Next)) |
| Chat vision encoder | **mmproj-Qwen3.8-Flash-Next-BF16** | 0.9 GB; `strata-vision` image reader | Qwen Community 1.0 | fetched by `scripts/strata-install.sh` |
| Decisions (`utility`, :9194) | **d1-2B** | 1.9B, Q8_0 + mmproj, ~2.0 GB; single-pass decisions over text, images and video, 32K context with 8K batch, 16 languages | LFM Open License v1.0 | [LiquidAI/d1-2B-GGUF](https://huggingface.co/LiquidAI/d1-2B-GGUF) |
| Embeddings (`utility`, :9195) | **EmbeddingGemma 2** | 744M, Q8_0 + mmproj, ~825 MB; 768-dim joint text/image/video/audio space | Apache-2.0 | [unsloth/embeddinggemma-2-GGUF](https://huggingface.co/unsloth/embeddinggemma-2-GGUF) |
| Reranking (`utility`, :9198) | **Qwen3-Reranker-0.6B** | 0.6B, Q8_0, ~610 MB; cross-encoder query–document scoring | Apache-2.0 | [Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp](https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp) |
| Images (`vision`, :9196) | **FLUX.3 Image Klein** | 5.5B, Q8_0, ~6.1 GB; text-to-image and multi-reference editing | FLUX Kommunity License (gated) | [unsloth/flux-3-image-klein-GGUF](https://huggingface.co/unsloth/flux-3-image-klein-GGUF) |
| Image text encoder | **Qwen3-VL-4B-Instruct** | 4.4B, Q8_0, ~4.3 GB; conditions and expands FLUX prompts | Apache-2.0 | [Qwen/Qwen3-VL-4B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF) |
| Image VAE | **FLUX.3 `ae.safetensors`** | 336 MB; decodes the FLUX latents | FLUX Kommunity License (gated) | [black-forest-labs/flux-3-image-klein](https://huggingface.co/black-forest-labs/flux-3-image-klein) |
| Speech-to-text (`audio`, :9191) | **Whisper large-v3** | 1.55B, CTranslate2, ~2.9 GB; multilingual ASR with word timings | MIT (Systran) | [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3) |
| Speaker diarization | **pyannote speaker-diarization-3.1** | segmentation-3.0 + WeSpeaker ResNet34, ~32 MB; speaker labels | MIT (gated) | [pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1) |
| Text-to-speech (`audio`, :9192) | **ZONOS3-Mini** (ggml PTQ) | 0.8B total / ~100M active; mixed Q4_0-expert/Q8_0-mixer backbone + default keep2 decoder, ~1.1 GB on disk, ~1.85 GB RAM, CPU-only; 27 preset voices, 44.1 kHz mono, 43 languages | Apache-2.0 weights, MIT runtime | [Zyphra/ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini) |
| Hires upscaler (optional) | **RealESRGAN_x4** | 64 MB; default for the `hires` route | BSD-3-Clause | [ai-forever/Real-ESRGAN](https://huggingface.co/ai-forever/Real-ESRGAN) |

Footprints are on-disk sizes. The chat model downloads ~128 GB (source GGUFs +
the prepared Strata pack, `models/strata/`) and runs from ~68 GB of it; the
MTP draft layer adds ~5 GB. The rest of the stack is unchanged.

WhisperX downloads language-specific wav2vec2 alignment models into
`data/whisper-data` on demand, so its cache grows with the languages you use
(the current cache is ~13 GB after multilingual testing). FLUX.3 and pyannote
are gated: accept their terms with the same HF account as `HF_TOKEN`. Optional
FLUX-compatible LoRAs and alternate ESRGAN upscalers go in `models/flux3/loras/`
and `models/flux3/upscalers/`; both directories are scanned live.

## Hardware budget

Designed and budgeted for the DGX Spark (GB10, 128 GB unified memory, `sm_121`).
The chat model (Flash-Next on Strata) is the memory anchor: ~68 GB of weights
mapped in place (`--mmap-experts`, no second copy) plus a streaming int8 KV
cache (~3.6 GB at 262K), ~75 GB resident. The ship set is chat + utility +
status (~95 GB); vision and audio are cold profiles (budgeted at another ~25 GB)
started on demand. ZONOS3-Mini TTS runs CPU-only (~1.85 GB RAM, no GPU memory),
so speech no longer competes with image generation for GPU memory. The watchdog
described in [operations.md](operations.md) sheds vision, then audio, then the
chat model — last — when available memory falls below 3 GiB.

## Storage layout

`models/` holds the weights: `models/strata/` (chat, installed by
`scripts/strata-install.sh`) and the service groups below (~10 GB beyond the
chat model). It is git-ignored and includes the `flux3/loras/` and
`flux3/upscalers/` add-on directories. `data/` holds the Whisper cache, the
Strata benchmark evidence, the Prometheus token file, the watchdog log and the
GPU textfile; it is also git-ignored. `config/` holds the dashboards, TTS voice
aliases, diffusion presets, prompt templates, Prometheus and Grafana
configuration and is committed. `.env` holds your tokens (and the `STRATA_REF`
and `ZONOS3_REF` pins) and is git-ignored.

## Download groups

```bash
./sparkstack.sh download all      # everything
./sparkstack.sh download llm      # chat: Strata terminal, engine, Flash-Next model
./sparkstack.sh download image    # FLUX.3, text encoder, VAE
./sparkstack.sh download utility  # decisions, embeddings, reranker
./sparkstack.sh download audio    # ZONOS3-Mini TTS (ggml backbone, decoder, voices)
```

`download` verifies the files each service references and fails with the missing
paths. Re-running a group only fetches what is absent or changed.
