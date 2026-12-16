# Text to speech

The public TTS service on port `:9192` is `tts-api`, an OpenAI-compatible
adapter in front of the CPU-only **ZONOS3-Mini** backend `tts-zonos3`. The
backend uses no GPU memory (no CUDA/NVFP4/Marlin kernel or driver dependency),
serves 44.1 kHz mono audio, and includes 27 preset voices plus two-stage text
normalization. It uses the auditioned mixed **Q4_0-expert / Q8_0-mixer** PTQ
backbone and the default `zac-keep2` decoder.

- **OpenAI-compatible route:** `POST /v1/audio/speech` (default MP3; WAV/PCM on
  request; accepts friendly voice aliases or speaker ids)
- **Health:** `GET /health` (also `/v2/health`)
- **Native API:** `/v2/speakers`, `/v2/generate`, `/v2/controls`,
  `/v2/capabilities` are proxied through the adapter
- **Gateway:** `http://spark:4000/v1/audio/speech` with model `zonos3`, or
  `POST /v1/audio/speech` with `LITELLM_MASTER_KEY`
- **Client:** [`../scripts/tts_client.py`](../scripts/tts_client.py)
- **Voice aliases:** [`../config/tts/voices.json`](../config/tts/voices.json)

## Quick start

```bash
./sparkstack.sh up audio          # audio ships by default; run this if it is stopped

./scripts/tts_client.py "SparkStack is up." --out hello.wav
./scripts/tts_client.py "Guten Morgen." --voice liesel --out hallo.wav
./scripts/tts_client.py --list-voices
```

The first request warms the service; later requests avoid model-load latency.
`scripts/tts_client.py` uses only the Python standard library.

## Voices

Aliases live in `config/tts/voices.json`; `--list-voices` resolves them to the
speaker ids exposed by `GET /v2/speakers`:

| Alias | Language | Voice |
|---|---|---|
| `imogen` *(default)* | `en_gb` | British English, female |
| `rupert` | `en_gb` | British English, male |
| `cillian` | `en_gb` | Irish English, male |
| `savannah` | `en_us` | American English, female |
| `wyatt` | `en_us` | American English, male |
| `jett` | `en_us` | American English, energetic male |
| `thaddeus` | `en_us` | American English, announcer male |
| `willow` | `en_us` | American English, soft female |
| `morgana` | `en_us` | English, theatrical female |
| `sakura` | `en_us` | English, anime-style female |
| `liesel` | `de` | German, female |
| `wolfgang` | `de` | German, male |
| `ximena` | `es` | Spanish, female |
| `rodrigo` | `es` | Spanish, male |
| `gaspard` | `fr_fr` | French, male |
| `ginevra` / `lorenzo` | `it` | Italian, female / male |
| `leonor` / `thiago` | `pt_br` | Portuguese, female / male |
| `minjun` / `seoyeon` | `ko` | Korean, male / female |
| `haoran` / `meilin` | `cmn` | Mandarin, male / female |
| `ananya` / `arjun` | `hi` | Hindi, female / male |
| `chaitanya` / `sravya` | `te` | Telugu, male / female |

The voice alias sets the default language (`imogen` → `en_gb`, `liesel` → `de`,
`ximena` → `es`). Override it with `--language`; the service also accepts any
ZONOS3 language code such as `en_us`, `en_gb`, `de`, `es`, `fr_fr`, `it`,
`pt_br`, `ja`, `cmn`, `ko`, `ru`, `ar`, `hi`, `te`, and 40+ others.

The adapter accepts either a friendly alias or a speaker id. The gateway/LibreChat
use model `zonos3`, voice aliases, and MP3 by default:

```bash
curl http://spark:4000/v1/audio/speech \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"zonos3","input":"SparkStack is up.","voice":"imogen"}' \
  --output hello.mp3

curl http://spark:9192/v2/speakers
curl http://spark:9192/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "zonos3",
    "input": "SparkStack is up.",
    "voice": "imogen",
    "response_format": "wav"
  }' \
  --output hello.wav
```

`GET /v2/speakers` returns the authoritative speaker ids; `original_name`
matches the speaker file in `models/tts/ZONOS3-Mini/gguf/voices/`. The adapter
maps aliases and defaults the language from the voice.

## OpenAI-compatible speech request

`POST /v1/audio/speech`

| Field | Default | Notes |
|---|---|---|
| `model` | required | Any string; use `zonos3` |
| `input` | required | Text to speak |
| `voice` | `imogen` via adapter | Alias from `config/tts/voices.json` or speaker id from `GET /v2/speakers` |
| `response_format` | `mp3` via adapter | `mp3` (streamed `audio/mpeg`, LibreChat-compatible), `wav` (16-bit PCM mono 44.1 kHz, buffered) or `pcm` (raw float32 mono 44.1 kHz, buffered); backend native default is `pcm` |
| `language` | from voice alias | Text normalization/pronunciation language code (`en_gb`, `de`, `es`, …) |
| `text_normalization` | `true` | Expands numbers, dates, currency and similar text |
| `max_tokens` | server limit (2000 frames ≈ 133 s) | Frame budget for generated audio |
| `seed` | random | Same seed + request reproduces the same audio |
| `temperature`, `top_p`, `topk`, `repetition_penalty` | model defaults | Sampling controls (defaults: 0.75, 0.69, 80, 2.4) |
| `speaker_mode`, `controls`, `speaker_embedding_*` | unset | Native ZONOS3 speaker/cloning and steering controls; see `/v2/capabilities` and `/v2/controls` |

The HTTP adapter defaults to streaming MP3 so OpenAI clients and LibreChat can
start playback immediately; request `wav` or `pcm` explicitly for raw formats.
ZIP and the VoiceDesign-era `speed`/`instruct` fields are not supported; the
adapter ignores those two fields (use `language` for phrase pacing and native
`/v2/generate` controls for finer steering), and an unsupported
`response_format` returns HTTP 400. LibreChat's Speech tab calls this adapter
directly (bypassing LiteLLM because the gateway buffers speech responses) with
aliases `imogen`, `rupert`, `liesel`, `wolfgang`, `ximena`, `rodrigo`.

For `response_format=mp3` (the default), the adapter opens ZONOS3's native
`/v2/generate` stream, converts float32 PCM frames to 16-bit PCM and feeds a
single LAME encoder, returning `audio/mpeg` chunks progressively. Measured
first-audio-byte latency was about **0.8 s** for a short sentence and **1.0 s**
for a 1,599-character script (previously the whole response had to finish,
taking 1.3–31 s before playback could start). LibreChat pipes the stream to its
client, which starts playback via MediaSource before synthesis finishes.

Long text is split at sentence/paragraph boundaries (`TTS_CHUNK_CHARS`, default
600 characters); each chunk is streamed sequentially into the same encoder, so
long replies play continuously and stay within the backend's ~133 s per-call
frame budget. `wav` and `pcm` remain buffered and are combined by the adapter.
The native `/v2/generate` route is unchanged.

## Python client

```bash
# voice alias (default: imogen); language defaults from the alias
./scripts/tts_client.py "Good morning, your appointment is confirmed." --out hello.wav

# German voice, explicit text file, reproducible seed
./scripts/tts_client.py --text-file script-de.txt --voice liesel --seed 1 --out de.wav

# Raw admissible output and discovery
./scripts/tts_client.py --list-voices
./scripts/tts_client.py "Hello." --format pcm --out hello.pcm

# point at another host
SPARKSTACK_TTS_URL=http://spark:9192 ./scripts/tts_client.py "Hello."
```

`--voice` accepts an alias or a speaker id. WAV output is validated by the
client; a bad voice or empty response exits non-zero with the server message.
Other options: `--language`, `--max-new-tokens`, `--seed`, `--api`,
`--timeout`.

## Quality and performance on the Spark

Measured with the default configuration on the GB10 (December 2026):

| Case | Audio | Render | Speed | Memory |
|---|---|---|---|---|
| English, German and Spanish 10–14 s clips | 44.1 kHz mono 16-bit | 5.0–6.0 s | **2.1–2.3× real time** | **~1.85 GB RSS, 0 GPU** |
| Warm service, same requests | — | — | CPU-only (about 3 cores) | — |

- The first process start loads the backbone and decoder in a few seconds;
  there is no CUDA graph capture or GPU geometry to wait for.
- The default voices were auditioned for naturalness against the previous
  TTS model; **Whisper large-v3 round-trip content matched on English, German
  and Spanish** with the default text normalization.
- Text normalization is enabled by default. For email addresses, phone numbers
  or unusual names, writing them out phonetically/separated as you want them
  spoken gives the most predictable pronunciation.
- The speech adapter streams MP3 progressively through a single LAME encoder
  and chunks inputs longer than `TTS_CHUNK_CHARS` (default 600 characters,
  changeable via env) at sentence boundaries; WAV/PCM requests are buffered
  and combined. The backend's ~133 s per-call frame budget applies to each
  chunk, and the service batches up to 2 syntheses concurrently.

## Troubleshooting

- **`unknown voice '…'`** — use `./scripts/tts_client.py --list-voices`; aliases
  are in `config/tts/voices.json` and native ids come from `GET /v2/speakers`.
- **400 validation error** — `response_format` was not `mp3`, `wav` or `pcm`.
  VoiceDesign-era `speed`/`instruct` fields are ignored by the adapter, not
  applied; use the native `/v2/generate` controls for steering.
- **Empty or missing audio** — check `http://spark:9192/health` and logs with
  `./sparkstack.sh logs tts-api` / `./sparkstack.sh logs tts-zonos3`.
- **Silent/raw bytes in another client** — old clients that sent no
  `response_format` against the native backend got PCM; through the adapter the
  default is valid MP3. Request WAV/PCM explicitly when you want those bytes.
- **Audio stops at the limit** — the HTTP adapter splits normal long text at
  sentence boundaries and stitches chunks, so this usually means the native
  `/v2/generate` route was called directly and hit the ~133 s frame budget;
  split the text or send it through `/v1/audio/speech`.
