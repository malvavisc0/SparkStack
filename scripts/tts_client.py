#!/usr/bin/env python3
"""Generate speech with the SparkStack ZONOS3-Mini TTS service."""

import argparse
import json
import os
import struct
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from client_support import fail, request_bytes, request_json, save_bytes

DEFAULT_API = os.environ.get("SPARKSTACK_TTS_URL", "http://localhost:9192")
DEFAULT_VOICE = os.environ.get("SPARKSTACK_TTS_VOICE", "imogen")
VOICES_FILE = Path(__file__).resolve().parent.parent / "config" / "tts" / "voices.json"

SERVER_LANGUAGES = (
    "en_us",
    "en_gb",
    "fr_fr",
    "de",
    "es",
    "it",
    "pt_br",
    "ja",
    "cmn",
    "ko",
    "ar",
    "bn",
    "bg",
    "cs",
    "da",
    "nl",
    "fi",
    "ka",
    "el",
    "gu",
    "he",
    "hi",
    "hu",
    "id",
    "kn",
    "ms",
    "ml",
    "mr",
    "no",
    "or",
    "pl",
    "pa",
    "ro",
    "ru",
    "sk",
    "sv",
    "tl",
    "ta",
    "te",
    "th",
    "tr",
    "uk",
    "ur",
    "vi",
)
LANGUAGE_ALIASES = {
    "en": "en_us",
    "en-us": "en_us",
    "english": "en_us",
    "en-gb": "en_gb",
    "british": "en_gb",
    "uk": "en_gb",
    "de": "de",
    "de-de": "de",
    "german": "de",
    "deutsch": "de",
    "es": "es",
    "es-es": "es",
    "spanish": "es",
    "espanol": "es",
    "español": "es",
    "fr": "fr_fr",
    "fr-fr": "fr_fr",
    "french": "fr_fr",
    "it": "it",
    "it-it": "it",
    "italian": "it",
    "pt": "pt_br",
    "pt-br": "pt_br",
    "portuguese": "pt_br",
    "ja": "ja",
    "ja-jp": "ja",
    "japanese": "ja",
    "ko": "ko",
    "ko-kr": "ko",
    "korean": "ko",
    "zh": "cmn",
    "zh-cn": "cmn",
    "chinese": "cmn",
    "mandarin": "cmn",
    "ru": "ru",
    "ru-ru": "ru",
    "russian": "ru",
    "ar": "ar",
    "arabic": "ar",
    "hi": "hi",
    "hindi": "hi",
    "te": "te",
    "telugu": "te",
}


def canonical_language(value: str) -> str | None:
    """Return a ZONOS3 language code, or None when unsupported."""
    name = value.strip().lower()
    if name in LANGUAGE_ALIASES:
        return LANGUAGE_ALIASES[name]
    normalized = name.replace("-", "_")
    if normalized in SERVER_LANGUAGES:
        return normalized
    return None


def wav_info(data: bytes) -> tuple[int, int, int, float] | None:
    """Return sample rate, channels, bits and duration for WAV data."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    position = 12
    rate = channels = bits = None
    data_size = None
    while position + 8 <= len(data):
        chunk = data[position : position + 4]
        size = struct.unpack("<I", data[position + 4 : position + 8])[0]
        start = position + 8
        if chunk == b"fmt " and start + 16 <= len(data):
            _format, channels, rate, _byte_rate, _align, bits = struct.unpack(
                "<HHIIHH",
                data[start : start + 16],
            )
        elif chunk == b"data":
            if size in (0, 0xFFFFFFFF):
                data_size = len(data) - start
            else:
                data_size = min(size, len(data) - start)
            break
        if size in (0, 0xFFFFFFFF):
            break
        position = start + size + (size & 1)
    if rate and channels and bits and data_size is not None:
        duration = data_size / (rate * channels * bits / 8)
        return rate, channels, bits, duration
    return None


def default_out(response_format: str) -> Path:
    """Return a timestamped output path (milliseconds avoid same-second collisions)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    return Path(f"speech-{stamp}.{response_format}")


def load_voices() -> dict[str, dict[str, str]]:
    """Load the friendly voice aliases from config/tts/voices.json."""
    try:
        raw = json.loads(VOICES_FILE.read_text())
    except (OSError, json.JSONDecodeError) as error:
        fail(f"cannot read voice aliases {VOICES_FILE}: {error}")
    voices = raw.get("voices") if isinstance(raw, dict) else None
    if not isinstance(voices, dict):
        fail(f"invalid voice aliases file: {VOICES_FILE}")
    return voices


def fetch_speakers(
    base: str,
    timeout: float,
    api_key: str | None = None,
) -> list[dict[str, Any]]:
    """Return the default and session speakers known to the service."""
    data = request_json(
        base + "/v2/speakers",
        method="GET",
        timeout=timeout,
        api_key=api_key,
    )
    speakers = data.get("speakers") if isinstance(data, dict) else None
    if not isinstance(speakers, list):
        fail("the service returned an invalid /v2/speakers response")
    return speakers


def resolve_voice(
    base: str,
    voice: str,
    timeout: float,
    api_key: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Resolve an alias or speaker id to (speaker, default language, label)."""
    speakers = fetch_speakers(base, timeout, api_key=api_key)
    voices = load_voices()
    by_id = {str(speaker.get("id")): speaker for speaker in speakers}
    if voice in voices:
        spec = voices[voice]
        match = next(
            (s for s in speakers if s.get("original_name") == spec.get("speaker")),
            None,
        )
        if match is None:
            fail(
                f"voice alias '{voice}' needs {spec.get('speaker')}, which this "
                "service did not load — check the TTS model download"
            )
        return (
            match,
            str(spec.get("language") or "en_us"),
            str(spec.get("label") or voice),
        )
    if voice in by_id:
        speaker = by_id[voice]
        language = "en_us"
        for spec in voices.values():
            if spec.get("speaker") == speaker.get("original_name"):
                language = str(spec.get("language") or language)
                break
        return speaker, language, str(speaker.get("label") or voice)
    aliases = ", ".join(sorted(voices))
    fail(
        f"unknown voice '{voice}'. Use an alias ({aliases}) or a speaker id from "
        f"{base}/v2/speakers; run --list-voices to see the mapping."
    )


def print_voices(
    base: str,
    timeout: float,
    api_key: str | None = None,
) -> None:
    """Print friendly voice aliases resolved against the running service."""
    speakers = fetch_speakers(base, timeout, api_key=api_key)
    voices = load_voices()
    by_name = {speaker.get("original_name"): speaker for speaker in speakers}
    print(f"{'alias':10}  {'language':5}  {'speaker id':25}  label")
    for alias in sorted(voices):
        spec = voices[alias]
        speaker = by_name.get(spec.get("speaker"))
        speaker_id = str(speaker.get("id")) if speaker else "(not loaded)"
        print(
            f"{alias:10}  {spec.get('language', ''):8}  {speaker_id:25}  "
            f"{spec.get('label', alias)}"
        )


def main() -> None:
    """Parse options and generate the speech file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="?", help='text to speak; use "-" for stdin')
    parser.add_argument("--text-file", type=Path)
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument(
        "--format",
        default="wav",
        choices=("wav", "pcm"),
        dest="response_format",
        help="wav (16-bit PCM WAV) or pcm (raw float32 mono at 44.1 kHz)",
    )
    parser.add_argument(
        "--language",
        help="language code or name (default: from the voice alias; e.g. "
        "en_gb, en_us, de, es, fr_fr, it, pt_br, ja, cmn, ko)",
    )
    parser.add_argument(
        "--max-new-tokens",
        type=int,
        help="frame budget (server max 2000)",
    )
    parser.add_argument("--seed", type=int)
    parser.add_argument("--list-voices", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--api", default=DEFAULT_API, help="service base URL")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("SPARKSTACK_API_KEY")
        or os.environ.get("LITELLM_MASTER_KEY"),
        help="bearer token for the LiteLLM gateway",
    )
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()

    base = args.api.rstrip("/")
    if args.list_voices:
        print_voices(base, args.timeout, api_key=args.api_key)
        return
    if args.text_file:
        try:
            text = args.text_file.read_text()
        except OSError as error:
            fail(f"cannot read {args.text_file}: {error}")
    elif args.text == "-":
        text = sys.stdin.read()
    else:
        text = args.text
    if not text or not text.strip():
        parser.error("provide text, --text-file, or text on stdin")

    speaker, default_language, label = resolve_voice(
        base, args.voice, args.timeout, api_key=args.api_key
    )
    if args.language:
        language = canonical_language(args.language)
        if language is None:
            parser.error(f"unsupported language: {args.language}")
    else:
        language = default_language

    payload: dict[str, Any] = {
        "model": "zonos3",
        "input": text,
        "voice": str(speaker["id"]),
        "language": language,
        "response_format": args.response_format,
    }
    if args.max_new_tokens is not None:
        payload["max_tokens"] = args.max_new_tokens
    if args.seed is not None:
        payload["seed"] = args.seed

    started = time.monotonic()
    data = request_bytes(
        base + "/v1/audio/speech",
        payload=payload,
        timeout=args.timeout,
        api_key=args.api_key,
    )
    elapsed = time.monotonic() - started

    info = wav_info(data) if args.response_format == "wav" else None
    if (args.response_format == "wav" and (not info or info[3] <= 0)) or not data:
        fail(
            "the service returned empty audio; check the voice and --language "
            "(use --list-voices for the available voices)"
        )

    out = args.out or default_out(args.response_format)
    if not out.suffix:
        out = out.with_suffix("." + args.response_format)
    save_bytes(out, data)

    details = [f"{len(data)} bytes", f"{elapsed:.2f}s render", label]
    if info:
        rate, channels, bits, duration = info
        details.insert(0, f"{duration:.2f}s audio")
        details.append(f"{rate} Hz, {channels} ch, {bits} bit")
    elif args.response_format == "pcm" and data:
        duration = len(data) / (44100 * 4)
        details.insert(0, f"{duration:.2f}s audio")
        details.append("44100 Hz, raw float32")
    print(f"saved {out} ({', '.join(details)})")


if __name__ == "__main__":
    main()
