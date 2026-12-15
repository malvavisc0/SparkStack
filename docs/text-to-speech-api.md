# Text to speech

The `tts-zonos3` service runs **ZONOS3-Mini** on port `:9192`. It is CPU-only
(no GPU memory, no CUDA/NVFP4 kernel or driver dependency), serves 44.1 kHz
mono audio, and includes 27 preset voices plus two-stage text normalization.
The package uses the auditioned mixed **Q4_0-expert / Q8_0-mixer** PTQ backbone
and the default `zac-keep2` decoder.

- **OpenAI-compatible route:** `POST /v1/audio/speech`
- **Native API:** `/v2/speakers`, `/v2/health`, `/v2/generate`, `/v2/controls`,
  `/v2/capabilities`
- **Client:** [`../scripts/tts_client.py`](../scripts/tts_client.py)
- **Voice aliases:** [`../config/tts/voices.json`](../config/tts/voices.json)

## Quick start

```bash
./sparkstack.sh up audio          # WhisperX + TTS are the cold `audio` profile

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

Direct API requests use the speaker id from `GET /v2/speakers` (the alias is a
client-side convenience):

```bash
curl http://spark:9192/v2/speakers

curl http://spark:9192/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "zonos3",
    "input": "SparkStack is up.",
    "voice": "default_b78b28baf5c31a1d",
    "language": "en_gb",
    "response_format": "wav"
  }' \
  --output hello.wav
```

`GET /v2/speakers` always returns the authoritative ids; `original_name`
matches the speaker file in `models/tts/ZONOS3-Mini/gguf/voices/`.

## OpenAI-compatible speech request

`POST /v1/audio/speech`

| Field | Default | Notes |
|---|---|---|
| `model` | required | Any string; use `zonos3` |
| `input` | required | Text to speak |
| `voice` | server default | A speaker id from `GET /v2/speakers` |
| `response_format` | `pcm` on the raw API | Use `wav` for a 16-bit PCM mono 44.1 kHz WAV (buffered); `pcm` streams raw float32 mono 44.1 kHz |
| `language` | `en_us` | Text normalization/pronunciation language code (`en_gb`, `de`, `es`, …) |
| `text_normalization` | `true` | Expands numbers, dates, currency and similar text |
| `max_tokens` | server limit (2000 frames ≈ 133 s) | Frame budget for generated audio |
| `seed` | random | Same seed + request reproduces the same audio |
| `temperature`, `top_p`, `topk`, `repetition_penalty` | model defaults | Sampling controls (defaults: 0.75, 0.69, 80, 2.4) |
| `speaker_mode`, `controls`, `speaker_embedding_*` | unset | Native ZONOS3 speaker/cloning and steering controls; see `/v2/capabilities` and `/v2/controls` |

`response_format` must be set explicitly if you want WAV; the raw API defaults
to streaming `pcm`. **MP3, ZIP and the VoiceDesign-era `speed` and `instruct`
fields are not part of this service** — sending them returns a validation error.
Use `language` for phrase pacing and the native `/v2/generate` controls for
finer steering.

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
- One request can generate up to ~133 s of audio (`max_tokens=2000`); split
  longer scripts into paragraphs. The service batches up to 2 syntheses
  concurrently.

## Troubleshooting

- **`unknown voice '…'`** — use `./scripts/tts_client.py --list-voices`; aliases
  are in `config/tts/voices.json` and native ids come from `GET /v2/speakers`.
- **422 / validation error** — an unsupported field (for example `speed`,
  `instruct`, or `response_format: "mp3"`) was sent; use `wav` or `pcm`.
- **Empty or missing audio** — check the service health at
  `http://spark:9192/v2/health` and logs with
  `./sparkstack.sh logs tts-zonos3`.
- **Audio stops at the limit** — a single request hit the ~133 s frame budget;
  split the text.
