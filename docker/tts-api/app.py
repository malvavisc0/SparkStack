"""OpenAI-compatible TTS adapter in front of the ZONOS3 native server."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

TTS_BACKEND = os.environ.get("TTS_BACKEND", "http://tts-zonos3:8000").rstrip("/")
VOICES_FILE = os.environ.get("TTS_VOICES_FILE", "/config/voices.json")
TIMEOUT = float(os.environ.get("TTS_TIMEOUT", "300"))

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
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(TTS_BACKEND + "/v1/audio/speech", json=payload)
    except httpx.HTTPError as error:
        raise HTTPException(502, f"TTS backend unavailable: {error}") from error
    if response.status_code != 200:
        raise HTTPException(
            response.status_code,
            response.text[:1000] or "TTS backend request failed",
        )
    data = response.content
    if requested_format == "mp3":
        return Response(content=await to_mp3(data), media_type="audio/mpeg")
    if requested_format == "pcm":
        return Response(content=data, media_type="audio/pcm")
    return Response(content=data, media_type="audio/wav")
