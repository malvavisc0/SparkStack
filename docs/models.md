# Models and hardware

SparkStack runs a fixed model set sized for the DGX Spark's 128 GB unified
memory. `./sparkstack.sh install` downloads the weights into `models/`; WhisperX
loads its models lazily into `data/whisper-data`.

## Model stack

| Role | Model | Details | License | Source |
|---|---|---|---|---|
| Chat + vision (`llm`, :9193) | **Qwen4-35B-A3B** (UD-Q4_K_XL) | 35B MoE, 3B active, ~43 GB model+cache resident (plus ~12 GiB slot sessions at 512K/parallel 2); 512K context configured with YaRN (1M capable; native trained 256K), text + image, reasoning and tool calling; served by Strata with MTP drafting; 97.7% top-answer / KL 0.015 vs BF16 on Strata checks | Qwen base model terms | [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) (from [Qwen/Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B)) |
| Chat vision encoder | **mmproj-BF16.gguf** (Qwen4-35B-A3B) | ~0.9 GB; Qwen4 image reader | Qwen base model terms | fetched by `scripts/strata-install.sh` |
| Decisions (`utility`, :9194) | **d1-2B** | 1.9B, Q8_0 + mmproj, ~2.0 GB; single-pass decisions over text, images and video, 32K context with 8K batch, 16 languages | LFM Open License v1.0 | [LiquidAI/d1-2B-GGUF](https://huggingface.co/LiquidAI/d1-2B-GGUF) |
| Embeddings (`utility`, :9195) | **EmbeddingGemma 2** | 744M, Q8_0 + mmproj, ~825 MB; 768-dim joint text/image/video/audio space | Apache-2.0 | [unsloth/embeddinggemma-2-GGUF](https://huggingface.co/unsloth/embeddinggemma-2-GGUF) |
| Reranking (`utility`, :9198) | **Qwen3-Reranker-0.6B** | 0.6B, Q8_0, ~610 MB; cross-encoder query–document scoring | Apache-2.0 | [Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp](https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp) |
| Images (`vision`, :9196) | **FLUX.3 Image Klein NVFP4** (default) + **BF16** option (ComfyUI v0.41.0) | 5.5B diffusion model; NVFP4 ~5.3 GB, BF16 ~11 GB; quality toggle, batch 1–4, text-to-image and multi-reference editing | FLUX.3 license (gated) | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) |
| Image text encoder | **Qwen3-VL-4B** | 4.4B, BF16, ~8.9 GB; conditions FLUX.3 prompts and references | Apache-2.0 (bundled in FLUX.3 repo) | same gated repo |
| Image VAE | **FLUX.2 VAE** | 336 MB `flux2-vae.safetensors`; decodes FLUX.3 latents | FLUX.3 license (gated) | same gated repo |
| Speech-to-text (`audio`, :9191) | **Whisper large-v3** | 1.55B, CTranslate2, ~2.9 GB; multilingual ASR with word timings | MIT (Systran) | [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3) |
| Speaker diarization (`audio`) | **NVIDIA Nemotron 3 Diarization** (default) | 99.2M, ~397 MB safetensors, CPU sidecar, up to 8 speakers, 16 kHz mono; ~0.5 s diarization for a 27 s clip; optional pyannote 3.1 fallback | OpenMDW-1.1 (ungated; commercial use allowed) | [nvidia/Nemotron-3-Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) |
| Text-to-speech (`audio`, :9192) | **ZONOS3-Mini** (ggml PTQ) | 0.8B total / ~100M active; mixed Q4_0-expert/Q8_0-mixer backbone + default keep2 decoder, ~1.1 GB on disk, ~1.85 GB RAM, CPU-only; 27 preset voices, 44.1 kHz mono, 43 languages; streaming MP3 starts in ~0.8 s | Apache-2.0 weights, MIT runtime | [Zyphra/ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini) |
| Hires upscalers | **RealESRGAN_x4** (default), **4x-UltraSharp**, **SeedVR2-3B NVFP4 + VAE** | 64 MB / 67 MB / ~2.5 GB; post-upscale options selected by `hires.upscaler` | BSD-3-Clause / see cards | [Real-ESRGAN](https://huggingface.co/ai-forever/Real-ESRGAN) · [4x-UltraSharp](https://huggingface.co/Afizi/4x-UltraSharp.pth) · [SeedVR2](https://huggingface.co/Comfy-Org/SeedVR2) |

Footprints are on-disk sizes. The chat model downloads ~36 GB (UD-Q4_K_XL
GGUF shards + word table, `models/strata/`) and the install prepares roughly
another ~27 GB (trunk view, pack and drafter runtime); it runs in ~43 GB
including the capped conversation cache. The MTP draft layer is prepared
alongside the model in `mtp-rt/`. The rest of the stack is unchanged.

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
The chat model (Qwen4-35B-A3B UD-Q4_K_XL on Strata) is the memory anchor:
~43 GB resident including its model cache (with the parked conversation cache
capped at 2048 MiB). The ship set is chat + utility + status + audio + apps
(~80 GB in use, leaving room for cold vision and headroom); audio starts warm by
default while vision is a cold profile started on demand. ComfyUI
(FLUX.3 Image Klein NVFP4) is capped at 48 GB and measured roughly 15 GiB above
baseline at 1 MP; ZONOS3-Mini TTS runs CPU-only (~1.85 GB RAM, no GPU memory),
and the Nemotron 3 Diarization sidecar runs CPU-only (~0.5 GB RAM, no GPU
memory), so speech no longer competes with image generation for GPU memory. Keep
headroom for 4 MP image passes and Whisper's lazy models — the watchdog
described in [operations.md](operations.md) sheds vision, then audio, then the
chat model — last — when available memory falls below 3 GiB.

## Storage layout

`models/` holds the weights: `models/strata/` (chat, installed by
`scripts/strata-install.sh`) and the service groups below (~36 GB beyond the
chat model). It is git-ignored and includes the
`flux3-klein-comfy/upscale_models/` add-on directory.
`data/` holds the Whisper cache, the Strata benchmark
evidence, the Prometheus token file, the watchdog log and the GPU textfile; it
is also git-ignored. `config/` holds the dashboards, TTS voice aliases,
ComfyUI model paths and workflow, prompt templates, Prometheus and Grafana
configuration and is committed. `.env` holds your tokens and the build/model
pins (`STRATA_REF`, `COMFYUI_REF`, `FLUX3_REF`, `FLUX3_MODEL_VARIANT`,
`ZONOS3_REF`, `NEMOTRON_DIARIZATION_REF`) and is git-ignored.

## Download groups

```bash
./sparkstack.sh download all      # everything
./sparkstack.sh download llm      # chat: Strata terminal, engine, Qwen4-35B-A3B UD-Q4_K_XL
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
  provided by the default Nemotron 3 Diarization sidecar. Whisper large-v3
  remains the 99-language default.
- **pyannote community-1**: optional fallback, separately gated; the HF gate
  still returned 403 on Dec 16, 2026, so the default is now the ungated
  Nemotron 3 Diarization sidecar. Set `DIARIZATION_BACKEND=pyannote` plus
  `DIARIZATION_MODEL=pyannote/speaker-diarization-community-1` after approval.
  Qwen4 chat now uses YaRN scaling for the configured 512K context (trained
  length 256K).
- **Qwen3-Reranker-4B Q4_K_M**: A/B on 18 SMB queries tied the 0.6B on NDCG/MRR
  while being ~1.6× slower and ~1.8 GB larger; kept as opt-in via
  `RERANK_MODEL_FILE`.
- **Qwen4-35B-A3B (UD-Q4_K_XL)** is the active chat/vision model as of December
  2026, replacing the heavier Qwen3.8-Flash-Next anchor. It keeps a 512K context
  configured with YaRN (trained 256K; 1M capable), native image input, MTP drafting, tool calling and
  thinking efforts `off|low|high|xhigh` (default `high`). Release checks put
  UD-Q4_K_XL at 97.7% top-answer agreement / KL 0.015 against BF16.
