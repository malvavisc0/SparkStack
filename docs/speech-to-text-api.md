# Speech to text

The `whisper-x` service runs WhisperX 3.8.6 with Whisper `large-v3-turbo` by
default on port `:9191` (set `WHISPER_MODEL=large-v3` for the larger model). It
transcribes an audio file, adds word timings, and assigns speaker labels. The
route is `POST /transcribe` with multipart form data. Whisper runs with
CTranslate2 `int8_float16` on CUDA to reduce memory (override with
`COMPUTE_TYPE`); the model and VAD are warmed on startup so `/health` only goes
healthy once transcription is ready.

Diarization runs by default on a CPU sidecar (`nemotron-diarizer`) so Whisper's
GPU memory is not competed for. A warm transcription of a 27 s two-speaker clip
took 10.0 s end-to-end; the Nemotron diarization step itself took about 0.5 s.
The full `/transcribe` route loads the alignment model on demand on first use.

The default diarization backend is **NVIDIA Nemotron 3 Diarization**
(`nvidia/Nemotron-3-Diarization`): 99.2M parameters, up to 8 speakers, 16 kHz
mono input, ungated OpenMDW-1.1 weights (commercial and non-commercial use
allowed). The sidecar runs Transformers 5.27.1 on CPU; files up to 350 s use
offline inference and longer recordings use the model's streaming mode. Speaker
labels are arrival-ordered (`SPEAKER_00`, `SPEAKER_01`, …).

Set `DIARIZATION_BACKEND=pyannote` to use the local pyannote pipeline instead
(`DIARIZATION_MODEL` selects its model; default
`pyannote/speaker-diarization-3.1`). If Nemotron fails, WhisperX logs a warning
and falls back to pyannote; if both fail it returns the transcription without
speaker labels. Restart the service after fixing the backend. The optional
`pyannote/speaker-diarization-community-1` upgrade is separately gated; this
account still receives 403 for it, so do not set it unless access is approved.


## OpenAI-compatible text route

`POST /v1/audio/transcriptions` accepts multipart `file` (plus optional
`language`, `model`, `response_format`, `prompt`, `temperature`) and returns
`{"text": "..."}`. It is text-only: it skips alignment and diarization and is
fast after the first warm-up request. LibreChat's microphone/Speech tab uses this
route through the gateway model `whisper-large-v3`
(`http://spark:4000/v1/audio/transcriptions`). The full `/transcribe` route
below remains the default for speaker-labelled, timestamped JSON.

```bash
curl http://spark:4000/v1/audio/transcriptions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -F file=@clip.wav -F model=whisper-large-v3 -F language=en
# {"text":"..."} — no speakers or timestamps
```

## Quick start

`scripts/transcribe_client.py` uploads the file, prints the transcript with
speaker labels, and can print word timings.

```bash
./scripts/transcribe_client.py two_speakers.wav --language en
```

```text
language: en
speakers: 2
duration: 8.48s
[00:00.03 - 00:00.37] SPEAKER_00: Hello.
[00:00.99 - 00:02.38] SPEAKER_00: This is the first speaker.
[00:03.00 - 00:04.34] SPEAKER_00: The weather is nice today.
[00:04.62 - 00:06.39] SPEAKER_01: And this is the second speaker.
[00:06.41 - 00:08.48] SPEAKER_01: I think it might rain later.
transcribed in 4.10s
```

Use `--words` for word timings and confidence scores, `--text-only` for a plain
transcript, `--json` for the raw response, and `--out transcript.json` to save it.

## Request

```bash
curl http://spark:9191/transcribe \
  -F file=@two_speakers.wav \
  -F language=en
```

The file field is named `file`. The older `audio_file` name returns a validation
error.

| Field | Meaning |
|---|---|
| `file` | Audio file. Required. WAV and MP3 were tested. |
| `language` | Language code such as `en`, or `auto`. The default is `auto`. |
| `num_speakers` | Target number of speakers; Nemotron keeps the N longest-duration speakers when it detects more (it cannot split one speaker into two). |
| `min_speakers` | Accepted for compatibility; ignored by Nemotron (use pyannote if you need a minimum-speaker hint). |
| `max_speakers` | Maximum number of speakers; Nemotron keeps the longest-duration speakers up to this limit. |

The response contains `status`, `language`, `segments`, `word_segments`,
`speakers`, `num_speakers`, `diarization_device` and `diarization_backend`
(`nemotron`, `pyannote`, or `unavailable`). Each segment has `start`, `end`,
`text`, `speaker`, and `words`. Each word has `start`, `end`, `word`, `score`
and `speaker`. Nemotron's threshold is configurable with
`DIARIZATION_THRESHOLD` (default `0.5`) on the `nemotron-diarizer` service.

Transcriptions are serialized: a request that arrives while another one is
running waits for it, because the shared models are not safe under concurrent
calls. `/health` keeps answering while a request waits.

## Speaker settings

Use `language` when you know it. On the 8.7 s clip, `language=en` took 4.08 s and
`auto` took 4.49 s, with the same text.

Nemotron detects speakers automatically (up to 8) from arrival-ordered speaker
channels. `num_speakers` and `max_speakers` trim extra speakers by total
duration; they cannot add a speaker the model merged. In a clean test with two
ZONOS3 voices, Nemotron found both speakers at the default threshold and
`num_speakers=1` / `max_speakers=1` reduced the output to one label as
expected.

The labels are anonymous (`SPEAKER_00`, `SPEAKER_01`). The service does not know
names. Map labels to people in your application if you need them.

## Word timings

Word timings are always present. `--words` prints them with the model's
confidence score:

```text
[00:00.99 - 00:02.38] SPEAKER_00: This is the first speaker.
    00:00.99 - 00:01.18 This score=0.873
    00:01.25 - 00:01.35 is score=0.686
    ...
```

Scores below about 0.5 point to unclear audio or a word cut at a boundary.
Check those words before using the transcript for anything strict.

## Long audio

WhisperX handles long recordings in one request; the Nemotron sidecar switches
from offline inference to its streaming mode (1.04 s latency configuration) for
audio longer than 350 s, where the offline window would exceed the model's
position limit. For multi-hour files, splitting at silence and transcribing the
parts in order still reduces GPU memory use and lets you recover from a failed
chunk.

## Troubleshooting

- `422` or a missing file error: send the audio in a field named `file`.
- Connection refused: audio ships by default; if it was stopped, run `./sparkstack.sh up audio`.
- The first real `/transcribe` request is slow: WhisperX loads the language
  aligner on demand and diarization warms up on first use; this is expected.
  The base transcription model/VAD warm during startup, so
  `/v1/audio/transcriptions` is ready as soon as `/health` is healthy.
  `./sparkstack.sh test` checks `/health` and the diarizer health, so send a
  short clip after a restart to warm the full `/transcribe` path.
  `./sparkstack.sh eval` checks gateway reachability for STT but does not
  transcribe audio; `scripts/transcribe_client.py` is the quickest manual clip
  check.
- Speaker labels are missing: check `diarization_backend` in the response and
  look for `Nemotron diarization failed` / `Diarization unavailable` in the
  WhisperX logs. Verify the sidecar with
  `./sparkstack.sh logs nemotron-diarizer` and `./sparkstack.sh test`. For the
  pyannote fallback, the HF account must have accepted that model's gated terms.
- Speaker labels swap between similar voices: pass `num_speakers` or
  `max_speakers`, or lower `DIARIZATION_THRESHOLD` (e.g. `0.4`) and restart the
  diarizer to detect more short speakers.
- Language detection is wrong on a short clip: pass the language code directly.
- An unsupported format fails: convert to WAV or MP3 first.

The service definition lives in `docker-compose.yaml`. General stack setup is
covered in the [README](../README.md).

## Evaluated upgrades

- **NVIDIA Nemotron 3 Diarization** — adopted as the default diarization backend
  (99.2M parameters, up to 8 speakers, OpenMDW-1.1, ungated 397 MB safetensors).
  Runs in the CPU `nemotron-diarizer` sidecar from
  `models/nemotron-diarization/`; verified on a 27 s two-speaker clip with
  correct alternating labels.

- **pyannote community-1** — optional and separately gated; the HF gate still
  returned 403 on Dec 16, 2026. Nemotron 3 Diarization is now the default
  (ungated, 8 speakers); to use community-1, set
  `DIARIZATION_BACKEND=pyannote` and
  `DIARIZATION_MODEL=pyannote/speaker-diarization-community-1` in `.env` after
  approval and restart the audio profile. Published gains over 3.1: AMI headset
  DER 17.0 vs 18.8, DIHARD 20.2 vs 21.4.
- **Qwen3-ASR-1.7B** (Apache-2.0, 30 languages + 22 Chinese dialects) was
  prototyped on the Spark in December 2026. Loading the 4.7 GB BF16 model took
  30.5 s (peak 4.7 GB GPU memory); warm transcription took 1.2–1.5 s per
  7–12 s clip (about 5–8× real time) and handled English, German, Spanish,
  digits, dates and emails accurately. It is not wired into the default
  `/transcribe` service yet because word timestamps require the separate
  Qwen3-ForcedAligner-0.6B model; speaker labels are provided by the default
  Nemotron 3 Diarization sidecar. A dedicated container/wrapper and a quality
  comparison against WhisperX are the next step. Whisper large-v3-turbo is the
  multilingual (99-language) default.
- **Whisper large-v3-turbo** (809M, default) is the smaller same-family model
  (99 languages, 809 RTFx vs 471 on H200 leaderboards, slightly higher WER
  8.75% vs 8.24%) chosen for lower memory and faster warm inference. Set
  `WHISPER_MODEL=large-v3` in `.env` when maximum transcription accuracy
  matters more than speed/memory.
