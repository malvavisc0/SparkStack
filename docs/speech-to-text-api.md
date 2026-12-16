# Speech to text

The `whisper-x` service runs WhisperX 3.8.6 with Whisper `large-v3` on port
`:9191`. It transcribes an audio file, adds word timings, and assigns speaker
labels. The route is `POST /transcribe` with multipart form data.

Diarization runs by default on this deployment and uses the GPU. A warm
transcription of the short update-check clip took 3.4 s. An 8.7 s two-speaker
clip took 4.1 s on the previous build, and a 41.5 s narration took 8.7 s. The
first request after a restart can take several minutes while the alignment and
diarization models load.

This build uses WhisperX 3.8.6 with the pyannote 3.1 diarization pipeline by
default. The pipeline uses AgglomerativeClustering, so it does not load the
gated community-1 PLDA model. If diarization cannot be loaded, the service
returns the transcription without speaker labels and logs a warning; restart it
after fixing access.

To try `pyannote/speaker-diarization-community-1` (published DER gains: AMI
headset 17.0 vs 18.8, DIHARD 20.2 vs 21.4), accept that gated model's terms with
the `HF_TOKEN` account, set `DIARIZATION_MODEL=pyannote/speaker-diarization-community-1`
in `.env`, and restart the audio profile. The service already reads the variable
and skips the 3.1 PLDA patch for community-1. Access is gated separately from
the 3.1 terms; without approval the service falls back to transcription-only
with speaker labels disabled.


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
| `num_speakers` | Exact number of speakers. |
| `min_speakers` | Lower bound when the count is unknown. |
| `max_speakers` | Upper bound when the count is unknown. |

The response contains `status`, `language`, `segments`, `word_segments`,
`speakers`, `num_speakers` and `diarization_device`. Each segment has `start`,
`end`, `text`, `speaker`, and `words`. Each word has `start`, `end`, `word`,
`score` and `speaker`.

Transcriptions are serialized: a request that arrives while another one is
running waits for it, because the shared models are not safe under concurrent
calls. `/health` keeps answering while a request waits.

## Speaker settings

Use `language` when you know it. On the 8.7 s clip, `language=en` took 4.08 s and
`auto` took 4.49 s, with the same text.

Use `num_speakers` when the count is known and stable. When it is not, leave it
out and set `min_speakers` and `max_speakers` instead. A wrong count can split
one voice into two labels or merge two voices into one.

The labels are anonymous (`SPEAKER_00`, `SPEAKER_01`). The service does not know
names. Map labels to people in your application if you need them.

The clean two-speaker test gave the same labels with and without
`num_speakers=2`, and the extra hint saved about 0.03 s. The hint matters more on
noisy or overlapping audio.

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

The 41.5 s narration returned 8 segments in 8.7 s. The response includes the full
transcript, so one request is fine for short recordings. For very long files,
split at silence and transcribe the parts in order. That keeps each request
smaller and lets you recover from a failed chunk.

## Troubleshooting

- `422` or a missing file error: send the audio in a field named `file`.
- Connection refused: start the audio profile with `./sparkstack.sh up audio`.
- The first real request is slow: WhisperX loads the aligner and diarizer on
  demand. `./sparkstack.sh test` checks `/health` only, so send a short clip after
  a restart to warm the transcription path. `./sparkstack.sh eval` exercises the
  core services, and `scripts/transcribe_client.py` is the quickest manual clip
  check.
- Speaker labels are missing even with a token: check the logs for
  `Diarization unavailable`. For 3.1/community-1 the HF account must have
  accepted that model's gated terms; correcting access requires a restart.
- Speaker labels swap between similar voices: pass `num_speakers`, or use
  `min_speakers` and `max_speakers` on longer recordings.
- Language detection is wrong on a short clip: pass the language code directly.
- An unsupported format fails: convert to WAV or MP3 first.

The service definition lives in `docker-compose.yaml`. General stack setup is
covered in the [README](../README.md).

## Evaluated upgrades (not yet default)

- **pyannote community-1** — the compose service already reads
  `DIARIZATION_MODEL`; set it to `pyannote/speaker-diarization-community-1` after
  accepting that model's separate gated terms with the `HF_TOKEN` account and
  restart the audio profile. The current account has not been approved for
  community-1, so the default stays 3.1 until that gate is accepted and a
  labelled-audio DER check is done. Published gains: AMI headset DER 17.0 vs
  18.8, DIHARD 20.2 vs 21.4.
- **Qwen3-ASR-1.7B** (Apache-2.0, 30 languages + 22 Chinese dialects) was
  prototyped on the Spark in December 2026. Loading the 4.7 GB BF16 model took
  30.5 s (peak 4.7 GB GPU memory); warm transcription took 1.2–1.5 s per
  7–12 s clip (about 5–8× real time) and handled English, German, Spanish,
  digits, dates and emails accurately. It is not wired into the default
  `/transcribe` service yet because word timestamps require the separate
  Qwen3-ForcedAligner-0.6B model and speaker labels still need pyannote; a
  dedicated container/wrapper and a quality comparison against WhisperX are the
  next step. Whisper large-v3 remains the multilingual (99-language) default.
- **Whisper large-v3-turbo** (809M) is a smaller same-family fallback (99
  languages, 809 RTFx vs 471 on H200 leaderboards, slightly higher WER 8.75% vs
  8.24%); not adopted because the quality-first SMB stack keeps large-v3.
