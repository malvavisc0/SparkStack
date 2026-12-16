"""OpenAI-compatible TTS adapter in front of the ZONOS3 native server."""

from __future__ import annotations

import array
import asyncio
import contextlib
import io
import json
import logging
import os
import re
import sys
import time
import wave
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

TTS_BACKEND = os.environ.get("TTS_BACKEND", "http://tts-zonos3:8000").rstrip("/")
VOICES_FILE = os.environ.get("TTS_VOICES_FILE", "/config/voices.json")
TIMEOUT = float(os.environ.get("TTS_TIMEOUT", "300"))
CHUNK_CHARS = int(os.environ.get("TTS_CHUNK_CHARS", "600"))
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[\u3002\uff01\uff1f])\s*|\n+")
FORWARDED_SPEECH_FIELDS = (
    "text_normalization",
    "max_tokens",
    "temperature",
    "top_p",
    "topk",
    "repetition_penalty",
    "speaker_mode",
    "controls",
)

try:
    with open(VOICES_FILE, encoding="utf-8") as handle:
        VOICES: dict[str, dict[str, str]] = json.load(handle)["voices"]
except (OSError, KeyError, json.JSONDecodeError):
    VOICES = {}

LANGUAGE_ALIASES = {
    "english": "en_us",
    "en": "en_us",
    "en-us": "en_us",
    "en-gb": "en_gb",
    "british": "en_gb",
    "german": "de",
    "deutsch": "de",
    "de": "de",
    "spanish": "es",
    "espanol": "es",
    "español": "es",
    "es": "es",
    "french": "fr_fr",
    "it": "it",
    "italian": "it",
    "pt": "pt_br",
    "portuguese": "pt_br",
    "ko": "ko",
    "korean": "ko",
    "ja": "ja",
    "japanese": "ja",
    "zh": "cmn",
    "chinese": "cmn",
    "cmn": "cmn",
    "hi": "hi",
    "hindi": "hi",
    "te": "te",
    "telugu": "te",
}

logger = logging.getLogger(__name__)
app = FastAPI(title="SparkStack TTS API", version="1.0")
SPEAKER_CACHE: dict[str, Any] = {"at": 0.0, "speakers": []}


def normalize_language(value: Any, fallback: str) -> str:
    if not value:
        return fallback
    raw = str(value).strip().lower()
    return LANGUAGE_ALIASES.get(
        raw, raw if raw in set(LANGUAGE_ALIASES.values()) else fallback
    )


async def fetch_speakers() -> list[dict[str, Any]]:
    now = time.monotonic()
    if SPEAKER_CACHE["speakers"] and now - SPEAKER_CACHE["at"] < 60:
        return SPEAKER_CACHE["speakers"]
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(TTS_BACKEND + "/v2/speakers")
        response.raise_for_status()
        speakers = response.json().get("speakers", [])
    SPEAKER_CACHE["at"] = now
    SPEAKER_CACHE["speakers"] = speakers
    return speakers


def match_alias_by_filename(filename: str) -> dict[str, str] | None:
    for spec in VOICES.values():
        if spec.get("speaker") == filename:
            return spec
    return None


async def resolve_voice(voice: str | None) -> tuple[str, str]:
    requested = (voice or "imogen").strip()
    if requested in VOICES:
        spec = VOICES[requested]
        speakers = await fetch_speakers()
        for item in speakers:
            if item.get("original_name") == spec.get("speaker"):
                return str(item["id"]), str(spec.get("language") or "en_us")
        raise HTTPException(
            400, f"voice alias {requested!r} is not loaded on the backend"
        )
    speakers = await fetch_speakers()
    by_id = {str(item.get("id")): item for item in speakers}
    by_name = {str(item.get("original_name")): item for item in speakers}
    if requested in by_id:
        item = by_id[requested]
        spec = match_alias_by_filename(str(item.get("original_name", "")))
        return requested, str((spec or {}).get("language") or "en_us")
    if requested in by_name:
        item = by_name[requested]
        spec = match_alias_by_filename(requested)
        return str(item["id"]), str((spec or {}).get("language") or "en_us")
    return requested, "en_us"


async def to_mp3(wav_bytes: bytes) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "wav",
        "-i",
        "pipe:0",
        "-codec:a",
        "libmp3lame",
        "-q:a",
        "4",
        "-f",
        "mp3",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate(wav_bytes)
    if process.returncode != 0:
        raise HTTPException(500, f"mp3 encoding failed: {stderr.decode()[:400]}")
    return stdout


def split_text(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    limit = max(1, limit)
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return [compact]
    units = [
        " ".join(part.split())
        for part in _SENTENCE_BREAK.split(text)
    ]
    units = [unit for unit in units if unit]
    chunks: list[str] = []
    current = ""
    for unit in units:
        if len(unit) > limit:
            if current:
                chunks.append(current)
                current = ""
            piece = ""
            for word in unit.split():
                if len(word) > limit:
                    if piece:
                        chunks.append(piece)
                        piece = ""
                    while len(word) > limit:
                        chunks.append(word[:limit])
                        word = word[limit:]
                    piece = word
                elif piece and len(piece) + 1 + len(word) > limit:
                    chunks.append(piece)
                    piece = word
                else:
                    piece = f"{piece} {word}".strip()
            current = piece
        elif not current:
            current = unit
        elif len(current) + 1 + len(unit) <= limit:
            current = f"{current} {unit}"
        else:
            chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return chunks


def combine_wav(parts: list[bytes]) -> bytes:
    if len(parts) == 1:
        return parts[0]
    output = io.BytesIO()
    params = None
    with wave.open(output, "wb") as writer:
        for part in parts:
            with wave.open(io.BytesIO(part), "rb") as reader:
                current = reader.getparams()
                signature = (current.nchannels, current.sampwidth, current.framerate)
                if params is None:
                    params = current
                    writer.setnchannels(current.nchannels)
                    writer.setsampwidth(current.sampwidth)
                    writer.setframerate(current.framerate)
                elif signature != (
                    params.nchannels,
                    params.sampwidth,
                    params.framerate,
                ):
                    raise HTTPException(
                        502, "TTS backend returned inconsistent WAV formats"
                    )
                writer.writeframes(reader.readframes(reader.getnframes()))
    return output.getvalue()


def float32_to_pcm16(data: bytes) -> bytes:
    samples = array.array("f")
    samples.frombytes(data)
    pcm = array.array(
        "h",
        (
            32767
            if sample >= 1.0
            else -32768
            if sample <= -1.0
            else int(sample * 32767.0)
            for sample in samples
        ),
    )
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


async def stream_mp3(
    text: str, speaker_id: str, language: str, fields: dict[str, Any]
) -> StreamingResponse:
    chunks = split_text(text)

    async def generate():
        try:
            lame = await asyncio.create_subprocess_exec(
                "lame",
                "--quiet",
                "-r",
                "-s",
                "44.1",
                "-m",
                "m",
                "-V",
                "4",
                "-",
                "-",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            logger.error("lame encoder unavailable: %s", error)
            return
        errors: list[str] = []

        async def feed():
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                    for index, chunk in enumerate(chunks, 1):
                        request_payload = {
                            **fields,
                            "text": chunk,
                            "speaker_embedding_id": speaker_id,
                            "language": language,
                            "stream": True,
                            "format": "pcm",
                        }
                        async with client.stream(
                            "POST", TTS_BACKEND + "/v2/generate", json=request_payload
                        ) as response:
                            if response.status_code != 200:
                                detail = (await response.aread())[:1000].decode(
                                    errors="replace"
                                )
                                raise RuntimeError(
                                    "TTS backend request failed on chunk "
                                    f"{index}/{len(chunks)}: "
                                    + (detail or "unknown error")
                                )
                            if (
                                response.headers.get("x-audio-format", "float32")
                                != "float32"
                            ):
                                raise RuntimeError("unexpected TTS audio stream format")
                            carry = b""
                            async for raw in response.aiter_bytes():
                                if not raw:
                                    continue
                                buffer = carry + raw
                                usable = len(buffer) - (len(buffer) % 4)
                                if usable == 0:
                                    carry = buffer
                                    continue
                                carry = buffer[usable:]
                                if lame.stdin is None:
                                    raise RuntimeError("LAME input is closed")
                                lame.stdin.write(float32_to_pcm16(buffer[:usable]))
                                await lame.stdin.drain()
                if lame.stdin is not None:
                    lame.stdin.close()
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    lame.kill()
                raise
            except Exception as error:
                errors.append(str(error))
                with contextlib.suppress(ProcessLookupError):
                    lame.kill()

        feed_task = asyncio.create_task(feed())
        try:
            while True:
                block = await lame.stdout.read(65536)
                if not block:
                    break
                yield block
        finally:
            if not feed_task.done():
                feed_task.cancel()
                with contextlib.suppress(ProcessLookupError):
                    lame.kill()
            await asyncio.gather(feed_task, return_exceptions=True)
            try:
                await asyncio.wait_for(lame.wait(), timeout=5)
            except asyncio.TimeoutError:
                lame.kill()
                await lame.wait()
            stderr = b""
            if lame.stderr is not None:
                stderr = await lame.stderr.read()
            if errors:
                logger.error("TTS stream failed: %s", errors[0])
            elif stderr.strip() and b"libsndfile" not in stderr:
                logger.warning("LAME: %s", stderr.decode(errors="replace")[:300])

    return StreamingResponse(
        generate(),
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/health")
@app.get("/v2/health")
async def health() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(TTS_BACKEND + "/v2/health")
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise HTTPException(503, f"TTS backend unavailable: {error}") from error
    return {"status": "ok"}


@app.api_route("/v2/{path:path}", methods=["GET", "POST", "DELETE"])
async def proxy_v2(path: str, request: Request) -> Response:
    body = await request.body()
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in ("host", "content-length", "connection", "accept-encoding")
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.request(
            request.method,
            TTS_BACKEND + "/v2/" + path,
            content=body,
            headers=headers,
            params=request.query_params,
        )
    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type"),
    )


@app.post("/v1/audio/speech")
async def speech(body: dict[str, Any]) -> Response:
    text = body.get("input")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(400, "input is required")
    requested_format = str(body.get("response_format") or "mp3").lower()
    if requested_format not in ("mp3", "wav", "pcm"):
        raise HTTPException(400, "response_format must be mp3, wav or pcm")
    speaker_id, default_language = await resolve_voice(body.get("voice"))
    language = normalize_language(body.get("language"), default_language)
    backend_format = "pcm" if requested_format == "pcm" else "wav"
    payload = {
        "model": "zonos3",
        "input": text,
        "voice": speaker_id,
        "language": language,
        "response_format": backend_format,
    }
    if body.get("seed") is not None:
        payload["seed"] = body["seed"]
    for field in FORWARDED_SPEECH_FIELDS:
        if body.get(field) is not None:
            payload[field] = body[field]
    for field, value in body.items():
        if field.startswith("speaker_embedding_") and value is not None:
            payload[field] = value
    fields: dict[str, Any] = {}
    if body.get("seed") is not None:
        fields["seed"] = body["seed"]
    for field in FORWARDED_SPEECH_FIELDS:
        if body.get(field) is not None:
            fields[field] = body[field]
    for field, value in body.items():
        if field.startswith("speaker_embedding_") and value is not None:
            fields[field] = value
    if requested_format == "mp3":
        return await stream_mp3(text, speaker_id, language, fields)
    chunks = split_text(text)
    gathered: list[bytes] = []
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            for index, chunk in enumerate(chunks, 1):
                payload["input"] = chunk
                response = await client.post(
                    TTS_BACKEND + "/v1/audio/speech", json=payload
                )
                if response.status_code != 200:
                    raise HTTPException(
                        response.status_code,
                        f"TTS backend request failed on chunk {index}/{len(chunks)}: "
                        + (response.text[:1000] or "unknown error"),
                    )
                gathered.append(response.content)
    except httpx.HTTPError as error:
        raise HTTPException(502, f"TTS backend unavailable: {error}") from error
    if requested_format == "pcm":
        return Response(content=b"".join(gathered), media_type="audio/pcm")
    return Response(content=combine_wav(gathered), media_type="audio/wav")
