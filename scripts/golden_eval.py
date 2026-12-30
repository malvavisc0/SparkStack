#!/usr/bin/env python3
"""Run the SMB golden checks against the running SparkStack."""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import struct
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHAT = os.environ.get("SPARKSTACK_CHAT_URL", "http://localhost:9193").rstrip("/")
DEFAULT_EMBED = os.environ.get("SPARKSTACK_EMBED_URL", "http://localhost:9195").rstrip(
    "/"
)
DEFAULT_RERANK = os.environ.get("SPARKSTACK_RERANK_URL", "http://localhost:9198").rstrip(
    "/"
)
DEFAULT_TTS = os.environ.get("SPARKSTACK_TTS_URL", "http://localhost:9192").rstrip("/")
DEFAULT_IMAGE = os.environ.get("SPARKSTACK_IMAGE_URL", "http://localhost:9196").rstrip(
    "/"
)
DEFAULT_GATEWAY = os.environ.get(
    "SPARKSTACK_GATEWAY_URL", "http://localhost:4000"
).rstrip("/")
DEFAULT_LIBRECHAT = os.environ.get(
    "SPARKSTACK_LIBRECHAT_URL", "http://localhost:3080"
).rstrip("/")


class EvalError(RuntimeError):
    """A golden check did not meet its expectation."""


def request_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 120,
) -> dict[str, Any]:
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body, headers=headers or {})
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def status_code(url: str, timeout: float = 15) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def dot(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def cosine(left: list[float], right: list[float]) -> float:
    return dot(left, right) / (math.sqrt(dot(left, left)) * math.sqrt(dot(right, right)))


def embed_texts(base: str, texts: list[str], timeout: float) -> list[list[float]]:
    payload = {"model": "embeddinggemma-2", "input": texts}
    data = request_json(base + "/v1/embeddings", payload, timeout=timeout)
    by_index = {item["index"]: item["embedding"] for item in data["data"]}
    return [by_index[index] for index in range(len(texts))]


def speaker_for_alias(base: str, alias: str, timeout: float) -> str:
    voices = json.loads((ROOT / "config/tts/voices.json").read_text())["voices"]
    target = voices[alias]["speaker"]
    speakers = request_json(base + "/v2/speakers", timeout=timeout)["speakers"]
    for speaker in speakers:
        if speaker.get("original_name") == target:
            return str(speaker["id"])
    raise EvalError(f"speaker alias {alias} not loaded")


def request_code(
    url: str,
    *,
    method: str = "POST",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 15,
) -> int:
    data = json.dumps(payload).encode() if payload is not None else b""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if payload is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def check_gateway(base: str, key: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    auth = {"Authorization": f"Bearer {key}"}
    if status_code(base + "/v1/models", timeout) != 401:
        raise EvalError("unauthenticated /v1/models did not return 401")
    response = request_json(
        base + "/v1/models",
        headers=auth,
        timeout=timeout,
    )
    ids = {item["id"] for item in response.get("data", [])}
    required = {
        "sparkstack-chat",
        "embeddinggemma-2",
        "sparkstack-image",
        "qwen3-reranker",
        "zonos3",
        "whisper-large-v3",
    }
    missing = required - ids
    if missing:
        raise EvalError(f"gateway model list missing: {', '.join(sorted(missing))}")
    if status_code(base + "/v2/speakers", timeout) != 401:
        raise EvalError("unauthenticated /v2/speakers did not return 401")
    if request_code(base + "/v2/speakers", method="GET", headers=auth) != 200:
        raise EvalError("authenticated /v2/speakers did not return 200")
    if request_code(base + "/v1/systemone", payload={}, timeout=timeout) != 401:
        raise EvalError("unauthenticated /v1/systemone did not return 401")
    if (
        request_code(base + "/v1/systemone", headers=auth, payload={}, timeout=timeout)
        != 400
    ):
        raise EvalError("authenticated /v1/systemone did not reach the decision service")
    if request_code(base + "/sdcpp/v1/job?id=missing", method="GET", headers=auth) != 404:
        raise EvalError("authenticated /sdcpp/v1/job did not reach the image service")
    if request_code(base + "/stt/transcribe", headers=auth, timeout=timeout) != 422:
        raise EvalError("authenticated /stt/transcribe did not reach WhisperX")
    rerank = request_json(
        base + "/v1/rerank",
        {
            "model": "qwen3-reranker",
            "query": "employment notice",
            "documents": [
                "Corporate tax rates are published annually.",
                "The Labour Code requires 30 calendar days notice.",
            ],
        },
        headers=auth,
        timeout=timeout,
    )
    if not rerank.get("results"):
        raise EvalError("authenticated /v1/rerank returned no results")
    return {
        "elapsed_s": round(time.monotonic() - started, 2),
        "detail": (
            f"auth enforced; {len(ids)} models; pass-through routes for "
            "decisions, STT, TTS speakers and native image jobs ok"
        ),
    }


def check_librechat(base: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    config = request_json(base + "/api/config", timeout=timeout)
    registration = config.get("registrationEnabled")
    if config.get("appTitle") != "LibreChat" or not isinstance(registration, bool):
        raise EvalError("LibreChat config endpoint unexpected")
    state = "enabled" if registration else "disabled"
    return {
        "elapsed_s": round(time.monotonic() - started, 2),
        "detail": f"UI config reachable; registration {state}",
    }


def check_chat(
    base: str, cases: list[dict[str, Any]], key: str, timeout: float
) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        started = time.monotonic()
        try:
            payload = {
                "model": "sparkstack-chat",
                "messages": [{"role": "user", "content": case["prompt"]}],
                "max_tokens": 32,
                "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            response = request_json(
                base + "/v1/chat/completions",
                payload,
                headers={"Authorization": f"Bearer {key}"},
                timeout=timeout,
            )
            content = str(response["choices"][0]["message"].get("content") or "").strip()
            lowered = content.lower()
            if not any(term.lower() in lowered for term in case["expect"]):
                raise EvalError(f"unexpected answer: {content[:160]!r}")
            results.append(
                {
                    "name": case["name"],
                    "passed": True,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": content[:120],
                }
            )
        except Exception as error:
            results.append(
                {
                    "name": case["name"],
                    "passed": False,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": str(error),
                }
            )
    return results


def check_retrieval(
    base: str, cases: list[dict[str, Any]], timeout: float
) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        started = time.monotonic()
        try:
            prefixed = [
                f"task: search result | query: {case['query']}",
                f"title: none | text: {case['relevant']}",
                f"title: none | text: {case['irrelevant']}",
            ]
            raw = [case["query"], case["relevant"], case["irrelevant"]]
            prefixed_vectors = embed_texts(base, prefixed, timeout)
            raw_vectors = embed_texts(base, raw, timeout)
            prefixed_gap = cosine(prefixed_vectors[0], prefixed_vectors[1]) - cosine(
                prefixed_vectors[0], prefixed_vectors[2]
            )
            raw_gap = cosine(raw_vectors[0], raw_vectors[1]) - cosine(
                raw_vectors[0], raw_vectors[2]
            )
            if prefixed_gap <= 0:
                raise EvalError(
                    f"prefixed relevant cosine not higher (gap {prefixed_gap:.4f})"
                )
            results.append(
                {
                    "name": case["name"],
                    "passed": True,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": f"gap prefixed={prefixed_gap:.4f} raw={raw_gap:.4f}",
                }
            )
        except Exception as error:
            results.append(
                {
                    "name": case["name"],
                    "passed": False,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": str(error),
                }
            )
    return results


def check_rerank(
    base: str, cases: list[dict[str, Any]], timeout: float
) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        started = time.monotonic()
        try:
            response = request_json(
                base + "/v1/rerank",
                {"query": case["query"], "documents": case["documents"]},
                timeout=timeout,
            )
            ranked = sorted(
                response["results"],
                key=lambda item: item["relevance_score"],
                reverse=True,
            )
            top = ranked[0]["index"] if ranked else None
            if top != case["expected"]:
                raise EvalError(f"top document was {top}, expected {case['expected']}")
            results.append(
                {
                    "name": case["name"],
                    "passed": True,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": f"top={top} score={ranked[0]['relevance_score']:.4f}",
                }
            )
        except Exception as error:
            results.append(
                {
                    "name": case["name"],
                    "passed": False,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": str(error),
                }
            )
    return results


def check_tts(config: dict[str, Any], base: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    try:
        voice_id = speaker_for_alias(base, config["voice_alias"], timeout)
        payload = {
            "model": "zonos3",
            "input": config["text"],
            "voice": voice_id,
            "language": "en_gb",
            "response_format": "wav",
        }
        request = urllib.request.Request(
            base + "/v1/audio/speech",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            audio = response.read()
        if audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            raise EvalError("TTS returned non-WAV data")
        header = struct.unpack_from("<HHIIHH", audio, audio.find(b"fmt ") + 8)
        channels, rate, bits = header[1], header[2], header[5]
        if (channels, rate, bits) != (1, 44100, 16):
            raise EvalError(f"unexpected TTS format: {channels}ch {rate}Hz {bits}bit")
        duration = (len(audio) - 44) / (rate * channels * bits / 8)
        if duration < 0.4:
            raise EvalError(f"TTS audio too short: {duration:.2f}s")
        return {
            "name": "tts-wav",
            "passed": True,
            "elapsed_s": round(time.monotonic() - started, 2),
            "detail": f"{duration:.2f}s 44.1kHz mono 16-bit",
        }
    except Exception as error:
        return {
            "name": "tts-wav",
            "passed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "detail": str(error),
        }


def check_image(config: dict[str, Any], base: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    try:
        response = request_json(
            base + "/v1/images/generations",
            {
                "model": "flux-3-image-klein",
                "prompt": config["prompt"],
                "size": config["size"],
                "quality": "nvfp4",
            },
            timeout=timeout,
        )
        data = base64.b64decode(response["data"][0]["b64_json"])
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise EvalError("image response is not PNG")
        width, height = struct.unpack(">II", data[16:24])
        if (width, height) != (512, 512):
            raise EvalError(f"image is {width}x{height}, expected 512x512")
        return {
            "name": "image-nvfp4",
            "passed": True,
            "elapsed_s": round(time.monotonic() - started, 2),
            "detail": f"{width}x{height} PNG, {len(data)} bytes",
        }
    except Exception as error:
        return {
            "name": "image-nvfp4",
            "passed": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "detail": str(error),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/evals/golden.json")
    parser.add_argument("--out", type=Path, default=ROOT / "data/evals/latest.json")
    parser.add_argument("--chat-api", default=DEFAULT_CHAT)
    parser.add_argument("--embed-api", default=DEFAULT_EMBED)
    parser.add_argument("--rerank-api", default=DEFAULT_RERANK)
    parser.add_argument("--tts-api", default=DEFAULT_TTS)
    parser.add_argument("--image-api", default=DEFAULT_IMAGE)
    parser.add_argument("--gateway-api", default=DEFAULT_GATEWAY)
    parser.add_argument("--librechat-api", default=DEFAULT_LIBRECHAT)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--skip-image", action="store_true")
    parser.add_argument("--skip-tts", action="store_true")
    args = parser.parse_args()

    config = json.loads(args.config.read_text())
    checks: list[dict[str, Any]] = []

    def run(name: str, fn: Any) -> None:
        started = time.monotonic()
        try:
            result = fn()
            if isinstance(result, list):
                checks.extend(result)
            else:
                checks.append({"name": name, "passed": True, **result})
        except Exception as error:
            checks.append(
                {
                    "name": name,
                    "passed": False,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "detail": str(error),
                }
            )

    gateway_key = os.environ.get("LITELLM_MASTER_KEY", "")
    if gateway_key:
        run(
            "gateway-auth",
            lambda: check_gateway(args.gateway_api, gateway_key, args.timeout),
        )
    else:
        checks.append(
            {
                "name": "gateway-auth",
                "passed": False,
                "detail": "LITELLM_MASTER_KEY not set",
            }
        )
    run("librechat-config", lambda: check_librechat(args.librechat_api, args.timeout))
    checks.extend(
        check_chat(
            args.chat_api,
            config["chat"],
            os.environ.get("LITELLM_MASTER_KEY", ""),
            args.timeout,
        )
    )
    checks.extend(check_retrieval(args.embed_api, config["retrieval"], args.timeout))
    checks.extend(check_rerank(args.rerank_api, config["rerank"], args.timeout))
    if not args.skip_tts:
        checks.append(check_tts(config["tts"], args.tts_api, args.timeout))
    if not args.skip_image:
        checks.append(check_image(config["image"], args.image_api, args.timeout))

    passed = sum(1 for item in checks if item["passed"])
    failed = len(checks) - passed
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "passed": passed,
        "failed": failed,
        "checks": checks,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    for item in checks:
        mark = "PASS" if item["passed"] else "FAIL"
        elapsed = f"{item.get('elapsed_s', 0):6.2f}s"
        print(f"{mark}  {item['name']:<26} {elapsed}  {item.get('detail', '')}")
    print(f"\n{passed} passed, {failed} failed — report: {args.out}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
