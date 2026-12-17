# Image generation and editing

The `image-flux3` service runs **FLUX.3 Image Klein** on port `:9196`, now on
**ComfyUI v0.41.0** with the official BFL ComfyUI weights. Both diffusion
weights are installed: **NVFP4** (default, mixed precision: NVFP4 linear layers,
BF16 attention) and **BF16** (higher detail, slower). They share the
Qwen3-VL-4B BF16 text encoder and FLUX.2 VAE. Generation runs with 16 steps,
`euler` sampling, the `simple` scheduler, CFG 1.0. Hires ships with
`RealESRGAN_x4` as the fast default, `4x-UltraSharp` as a sharper ESRGAN
option, and `SeedVR2` (3B NVFP4) for detail-restoring upscales.

A warm 1024×1024 NVFP4 render takes about **8 s** (512×512 about **3 s**); the
first request after the container starts loads the models and takes ~12–15 s.
Prompt expansion adds about 1 s when the chat profile is running.

## Quick start

`scripts/flux_client.py` is a command line client built on the Python standard
library. It needs Python 3.10 or newer and no packages.

The client always expands the prompt through the local chat model before it
renders. That step needs the `llm` profile. Pass `--no-expand` to send the prompt
as-is, and `--show-prompt` to see the caption that was sent.

```bash
./scripts/flux_client.py generate "a red fox in a snowy forest, evening light" --out fox.png
./scripts/flux_client.py edit "change the mug to bright blue" mug.png --out mug-blue.png
./scripts/flux_client.py hires "a red fox in a snowy forest, evening light" --scale 1.5 --out fox-large.png
```

The client talks to the image service at `http://localhost:9196` and the chat
service at `http://localhost:9193` by default. Point it at another host with
`--api` and `--chat-api`, or with the `SPARKSTACK_IMAGE_URL` and
`SPARKSTACK_CHAT_URL` environment variables.

It prints the output path, the image dimensions and the time the job took. Add
`--seed` to reproduce a result. Individual pixels can still differ between runs
because the GPU kernels are not bit-exact, so compare images visually.

## Gallery

Four renders at 1024×1024 made with FLUX.3 Image Klein BF16 and prompt expansion
off from detailed scene prompts. The full prompts and seeds are recorded in
`config/image/gallery-prompts.json`, along with the README banner prompt.

<table>
  <tr>
    <td><img src="gallery/feel.jpg" alt="Rain-streaked window beside a warm brass lamp, an open notebook, a steaming mug and a chunky knit blanket on a wooden chair" width="420"><br><em>feel — rain-streaked window, a warm lamp, an open notebook and a heavy knit blanket.</em></td>
    <td><img src="gallery/desire.jpg" alt="A circular library at night with tiers of dark bookshelves, a spiral staircase and a glowing arched window at the top" width="420"><br><em>desire — a lit window at the top of a circular old library, reached only by the spiral stairs.</em></td>
  </tr>
  <tr>
    <td><img src="gallery/fear.jpg" alt="A long cold hall lined with empty steel shelves and books scattered face-down across the concrete floor" width="420"><br><em>fear — empty steel shelves in a cold hall, every book face-down on the floor.</em></td>
    <td><img src="gallery/enjoy.jpg" alt="A brass orrery and steaming tea beside a sleeping ginger cat on drawings in a sunlit workshop" width="420"><br><em>enjoy — a brass orrery half-built in afternoon sun, steaming tea, a ginger cat asleep on the drawings.</em></td>
  </tr>
</table>

## Prompt expansion

The model expects a full scene caption. The client sends the request through the
chat model with the templates in `config/image/`, adapted from BFL's FLUX.3
prompt upsampler, then renders the returned caption. Expansion may reword or
drop details, so pass `--no-expand` with a full caption when exact wording
matters, for example character continuity across a series. Edits use the first image
as context for the expansion. Multi-reference edits still send every reference
to the image model, but the caption writer sees only the first one.

Direct API calls bypass this step. If you call the OpenAI or native route
without the client, send a full caption instead of a short request. The
ComfyUI workflow's own Qwen3.5 prompt-upsampler branch is disabled; this stack
keeps its existing chat-model expansion so only the image models are loaded.

## Generate

The OpenAI route is the shortest path for simple integrations. It returns JSON,
not image bytes, so decode `data[0].b64_json` before writing the file:

```bash
curl -s http://spark:9196/v1/images/generations \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Full-color outdoor photograph, a red fox stands in a snowy forest at dusk, its orange fur catching the last light, dark evergreens behind it and soft snow in the foreground.", "size": "1024x1024"}' \
  | python3 -c 'import json,sys,base64; open("fox.png","wb").write(base64.b64decode(json.load(sys.stdin)["data"][0]["b64_json"]))'
```

The server generates at 1024×1024 when `size` is absent. That is the model's
native 1 MP size and the best detail per second. Sizes are rounded to multiples
of 16; the maximum base dimension is 4096. A direct 2048×2048 render works but
is slower; a RealESRGAN hires pass is faster for the same output size.

The OpenAI route accepts `<sd_cpp_extra_args>` in the prompt for per-request
overrides. Supported keys are `sample_params`, `seed`, and `hires`; sampler
fields go under `sample_params`:

```text
a red fox in a snowy forest <sd_cpp_extra_args>{"sample_params":{"sample_steps":16,"sample_method":"euler","scheduler":"simple"},"seed":42}</sd_cpp_extra_args>
```

The tag is removed before the prompt reaches the model. Both routes return
base64 JSON with PNG data; `response_format` is `b64_json` only. The native API
below is easier to use when a client needs to change several settings.

## Edit

`POST /v1/images/edits` uses multipart form data. Send one or more `image` or
`image[]` fields (up to 10; OpenAI SDKs and LibreChat use `image[]`). All images
are passed to FLUX.3 Klein as reference images; the first image is also the
source whose dimensions set the default output size (override with a `size`
form field). The prompt should describe the finished scene, not only the change.
The Python client expands the instruction first, using the first image as
context.

```bash
curl -s http://spark:9196/v1/images/edits \
  -F 'prompt=change the mug to bright blue, keep everything else the same' \
  -F image=@mug.png \
  | python3 -c 'import json,sys,base64; open("mug-blue.png","wb").write(base64.b64decode(json.load(sys.stdin)["data"][0]["b64_json"]))'
```

FLUX.3 Klein's ComfyUI workflow is reference-conditioned, not a masked inpainting
or instruction editor: all supplied images are encoded as reference latents and
the sampled image is generated fresh from the prompt plus those references.
There is no `strength` repaint control in this workflow. `strength` is accepted
for API compatibility but ignored; describe the full result you want in the
prompt and supply the right reference images. Prompt-driven edits work best when
the prompt names the subject and the complete desired scene.

The native API takes `init_image` as a base64 string and any extra references in
`ref_images`, up to 10 images in total; the Python client encodes both for you.

## Native async API

Submit a job to `POST /sdcpp/v1/img_gen`:

```bash
curl -s http://spark:9196/sdcpp/v1/img_gen \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Full-color outdoor photograph, a red fox stands in a snowy forest at dusk, orange fur catching the last light, dark evergreens behind it.",
    "width": 1024,
    "height": 1024,
    "seed": 42,
    "sample_params": {"sample_steps": 16, "sample_method": "euler", "scheduler": "simple"}
  }'
```

The service returns a job with an id, a status and a poll URL:

```json
{"id": "job_6ad37833_00000000", "status": "queued", "poll_url": "/sdcpp/v1/job?id=job_6ad37833_00000000"}
```

Poll the URL until `status` is `completed` or `failed`:

```bash
curl -s 'http://spark:9196/sdcpp/v1/job?id=job_6ad37833_00000000'
```

A completed job stores the image at `result.images[0].b64_json`. The `error`
field is `null` on success. The client in `scripts/flux_client.py` handles the
submit and poll loop for you. Jobs run one at a time through the ComfyUI queue.

## Hires and large output

Add a `hires` object to a native job for a two-pass render. The first pass makes
the base image; the second pass upscales it with a RealESRGAN model and resizes
it to the target dimensions with Lanczos:

```json
{
  "prompt": "Full-color outdoor photograph, a red fox stands in a snowy forest at dusk, orange fur catching the last light, dark evergreens behind it.",
  "width": 1024,
  "height": 1024,
  "hires": {
    "enabled": true,
    "upscaler": "RealESRGAN_x4",
    "scale": 1.5
  }
}
```

A scale of 1.5 turns a 1024×1024 base into a 1536×1536 output. Hires is a
post-upscale pass, not a second diffusion pass: `denoising_strength` and `steps`
are accepted for API compatibility but ignored.

| `hires.upscaler` | Type | Notes |
|---|---|---|
| `RealESRGAN_x4` (default) | ESRGAN `.pth` | Fast, balanced; ~4–5 s for a 512→768 render plus upscale |
| `4x-UltraSharp` | ESRGAN `.pth` | Sharper edges/textures; same tiny ESRGAN runtime; ~8–10 s for 512→768 total |
| `SeedVR2` | 3B diffusion upscaler (NVFP4) | Highest detail restoration; slower, loads SeedVR2 UNET+VAE; ~10–12 s for 512→768 total |

Names are case-insensitive; `.pth` is optional. Files live in
`models/flux3-klein-comfy/upscale_models/` (for ESRGAN family) and
`models/flux3-klein-comfy/diffusion_models/` + `vae/` (SeedVR2). SeedVR2 uses
more memory than ESRGAN; prefer it for final photo restores, not one-at-a-time
batch work with the chat model hot.

## Quality toggle (NVFP4 vs BF16)

Send `"quality": "nvfp4"` (default) or `"quality": "bf16"` on the OpenAI
generation/edit routes, the native job, or the `<sd_cpp_extra_args>` tag. The
Python client exposes `--quality nvfp4|bf16`. OpenAI quality names are accepted
as aliases: `auto` uses the server default; `low`, `medium`, and `standard` map
to `nvfp4`; `high`, `hd`, `xhigh`, and `max` map to `bf16`. This lets LibreChat's
`image_gen_oai`/`image_edit_oai` tools work unchanged (they send `quality` from
`auto|low|medium|high`). NVFP4 is the fast default; BF16 is the higher-detail
model (report ~10.6 s/1 MP vs 7.2 s/1 MP for NVFP4). Both models load from the
same workflow; switching quality causes the new UNET to load on the next
request. BF16's diffusion weights are ~11 GiB instead of ~5 GiB, so it needs
more unified-memory headroom when the chat model is also resident — try it
first with chat/vision-only memory or after stopping the vision profile when
memory is tight.

```text
a red fox in a snowy forest <sd_cpp_extra_args>{"quality":"bf16","seed":42}</sd_cpp_extra_args>
```

The default quality comes from `FLUX3_MODEL_VARIANT` in `.env` (`nvfp4` unless
set to `bf16`). `./sparkstack.sh download image` fetches both weight files and
the upscaler models.

## Batch generation

Ask for up to 4 images in one job with `n` (OpenAI routes and native jobs both
accept `n` or `batch_size`). One workflow runs the batch; the response `data`
(or native `result.images`) contains one entry per image. `--n` in the Python
client writes `name-1.png`, `name-2.png`, … when `n > 1`. Batches use the same
seed and sampled noise variants; hires runs the upscaler once per image.

```bash
./scripts/flux_client.py generate "four cozy bakery concepts" --n 2 --quality nvfp4 --out bakery.png
# writes bakery-1.png and bakery-2.png
```

Edits support `n` as well (up to 4 references-image batch outputs). Keep
batches to 1–2 when the full stack is resident; each extra image adds decode
time and memory pressure.

## Timings

Measured warm on the Spark with the NVFP4 model at 16 steps (no prompt
expansion), with the chat profile stopped so only the image models were large
residents:

| Output | Time |
|---|---|
| 512×512 | ~3 s |
| 1024×1024 | ~8 s |
| 1536×1536 hires from 1024×1024 | ~18 s |
| 512×512 edit | ~12 s |
| 1024×1024 edit | ~20 s |
| 512×512 two-reference edit | ~20 s |

The first request after the container starts pays a cold model-load cost of
roughly 12–15 s. With the full stack resident (Strata chat, Whisper, TTS,
monitoring) unified-memory pressure makes a 1024×1024 render take about
13–15 s instead of 8 s; it still completes with several GiB to spare. The BFL
recipe measured 7.2 s/1 MP for NVFP4 and 10.6 s/1 MP for BF16 on the same kind
of box; the adapter adds polling and transfer overhead. Timings vary with
prompt length, resolution, memory pressure and queue depth.

## Sampling settings

The recipe is tuned for 16 steps, `euler`, `simple`, CFG 1.0. The
`sample_method` accepts ComfyUI sampler names (`euler`, `euler_ancestral`,
`dpmpp_2m`, …) and maps the familiar `dpm++2m` spelling to `dpmpp_2m`.
Keep 16 steps for normal work; fewer steps reduce quality. NVFP4 preserves the
scene and composition well but can soften fine detail compared with BF16. The
higher-detail **BF16** model can be requested per call with `"quality":"bf16"`
(or made default with `FLUX3_MODEL_VARIANT=bf16` in `.env`). Both files are
downloaded by `./sparkstack.sh download image`. The default remains NVFP4.

| Field | What it does |
|---|---|
| `prompt` | The scene to draw. The client expands it into a caption first. |
| `negative_prompt` | Accepted, but inert at CFG 1.0 (distilled guidance). |
| `width`, `height` | Output size (rounded to multiples of 16; max 4096 for the base). |
| `sample_params.sample_steps` | Sampling steps. Default 16. |
| `sample_params.sample_method` | ComfyUI sampler name, default `euler`. |
| `sample_params.scheduler` | Sigma schedule, default `simple`. |
| `seed` | Top-level integer. Reproduces the composition; pixels can still vary. |
| `init_image` | Base64 source image (reference-conditioned edit). |
| `ref_images` | Additional base64 reference images; up to 10 images total. |
| `strength` | Accepted for compatibility; ignored by the reference workflow. |
| `hires` | Enables the upscale pass; choose `RealESRGAN_x4`, `4x-UltraSharp`, or `SeedVR2`. |
| `quality` | `nvfp4` (default, fast) or `bf16` (higher detail, heavier); OpenAI aliases `auto`, `low`/`medium`/`standard`, `high`/`hd` supported. |
| `n` / `batch_size` | Images per batch, 1–4 (default 1). |
| `lora` | Not supported by the ComfyUI workflow (returns an error). |

## Add-ons

Bundled upscalers: `RealESRGAN_x4.pth`, `4x-UltraSharp.pth`, and the SeedVR2
3B NVFP4 model with its VAE. Add further ESRGAN-family `.pth` files to
`models/flux3-klein-comfy/upscale_models/` and pass their filename in
`hires.upscaler`. FLUX-compatible LoRAs are not loaded by the current ComfyUI
workflow; the `lora` request field is retired.

## Troubleshooting

- A JSON response with no image means the request failed. Print the full body
  and check `error`.
- Connection refused means the service is not running. Start the vision profile
  with `./sparkstack.sh up vision`, and the LLM profile with
  `./sparkstack.sh up llm` for prompt expansion. Check the cards at `:9190`.
- A native job that stays queued is waiting behind another render. Poll the job
  id and check `./sparkstack.sh logs image-flux3`.
- ComfyUI is memory-capped at 48 GB. The measured 1 MP footprint is roughly
  15 GiB above baseline; with the full stack resident a 1024×1024 render still
  leaves several GiB free, but 4 MP renders need more headroom. For a lower
  memory peak, set `COMFY_EXTRA_ARGS=--vram-headroom 16` in `.env` and restart
  the image service (ComfyUI offloads more weights and runs slower), or stop
  the vision profile when chat and other GPU work need the full box. Watch the
  status card and watchdog.
- Text in images is unreliable at NVFP4 and 16 steps. Keep lettering out of the
  prompt; negative prompts do not take effect at CFG 1.0.
- If the image service fails to start, check that the gated FLUX.3 ComfyUI repo
  (`black-forest-labs/flux-3-image-klein-comfy`) license was accepted for the
  account behind `HF_TOKEN`.

## Python client

The client has three commands. Run `scripts/flux_client.py <command> --help` for
the full flag list.

| Command | Use |
|---|---|
| `generate` | Text to image. Accepts `--width`, `--height`, `--steps`, `--sampler`, `--scheduler`, `--seed`, `--negative` and `--out`. |
| `edit` | Reference-conditioned edit. Pass the init image first, then optional references (up to 10 total). `--strength` is accepted but has no effect in the ComfyUI workflow. |
| `hires` | Base render plus RealESRGAN upscale. Accepts `--scale`, `--upscaler`, `--width` and `--height`; `--denoise` and `--hires-steps` are accepted for compatibility and ignored. |

All three accept `--api`, `--chat-api`, `--upsample-model`, `--no-expand`,
`--show-prompt`, `--timeout`, `--seed`, `--steps`, `--sampler`, `--scheduler`,
`--quality nvfp4|bf16`, `--n` and `--out`. `edit` renders at the first image's
dimensions (derived by the service, EXIF-rotation aware) unless you pass
`--width` and `--height`. `--n > 1` saves numbered outputs.

The service definition lives in `docker-compose.yaml`. Stack setup and
monitoring are covered in the [README](../README.md).
