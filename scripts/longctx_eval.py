#!/usr/bin/env python3
"""Long-context evaluation for a SparkStack chat endpoint.

Builds a synthetic haystack with planted passphrases, measures cold/warm TTFT,
decode throughput and needle recall at each requested context size, and samples
MemAvailable from /proc/meminfo while the run is in flight.
"""

import argparse
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from client_support import fail

DEFAULT_API = os.environ.get("SPARKSTACK_CHAT_URL", "http://localhost:9193")
DEFAULT_API_KEY = os.environ.get("SPARKSTACK_API_KEY") or os.environ.get(
    "LITELLM_MASTER_KEY"
)

WORDS = [
    "amber", "basalt", "cobalt", "copper", "delta", "ember", "falcon",
    "garnet", "harbor", "indigo", "jasper", "kelp", "lantern", "marble",
    "nectar", "onyx", "pepper", "quartz", "river", "saffron", "timber",
    "umber", "violet", "willow", "xenon", "yarrow", "zephyr", "anchor",
    "bramble", "canyon", "dune", "estuary", "fjord", "glacier", "heath",
    "inlet", "juniper", "knoll", "lagoon", "meadow", "nimbus", "orchard",
    "prairie", "quill",
]

TOPICS = (
    "the survey crew logged soil moisture along the northern ridge",
    "a maintenance note describes the pump seal replacement interval",
    "the archive index lists field notebooks by season and district",
    "the observatory schedule rotates dome access every third night",
    "the ferry timetable shifts by twenty minutes during low water",
    "the orchard inventory tracks grafted rows against rootstock lots",
    "the workshop log records lathe settings for the bronze batch",
    "the herbarium drawer labels were re-inked after the flood",
    "the trail crew cleared the switchbacks before the first snow",
    "the kiln diary notes glaze batches and their firing profiles",
)


def make_passphrase(rng: random.Random) -> str:
    return f"{rng.choice(WORDS).upper()}-{rng.randint(100, 999)}"


def build_haystack(
    target_chars: int,
    needles: int,
    depths: list[float],
    rng: random.Random,
) -> tuple[str, list[str]]:
    """Return haystack text with `needles` passphrases planted at `depths`."""
    passphrases = [make_passphrase(rng) for _ in range(needles)]
    sentences = []
    total_chars = 0
    while total_chars < target_chars:
        topic = rng.choice(TOPICS)
        detail = rng.choice(WORDS)
        count = rng.randint(2, 9)
        sentence = (
            f"Entry {len(sentences) + 1}: {topic}, recorded near the {detail} "
            f"marker after {count} checks."
        )
        sentences.append(sentence)
        total_chars += len(sentence) + 1
    positions = sorted({int(d * len(sentences)) for d in depths})
    while len(positions) < needles:
        positions.append(rng.randint(0, len(sentences) - 1))
    positions = sorted(positions[:needles])
    for slot, (passphrase, position) in enumerate(
        zip(passphrases, positions, strict=True), start=1
    ):
        sentences[position] += f" The passphrase for slot {slot} is {passphrase}."
    return "\n".join(sentences), passphrases


def mem_available_kib() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


class MemSampler(threading.Thread):
    def __init__(self, interval: float = 1.0) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self.low_kib: int | None = None
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            value = mem_available_kib()
            if value is not None and (self.low_kib is None or value < self.low_kib):
                self.low_kib = value
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()


def stream_chat(
    url: str,
    model: str,
    prompt: str,
    max_tokens: int,
    api_key: str | None,
    timeout: float,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    data = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        f"{url.rstrip('/')}/v1/chat/completions", data=data, headers=headers
    )
    started = time.monotonic()
    first_token = None
    chunks = 0
    text_parts: list[str] = []
    usage: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                event = json.loads(body)
                if event.get("usage"):
                    usage = event["usage"]
                for choice in event.get("choices", []):
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        if first_token is None:
                            first_token = time.monotonic() - started
                        text_parts.append(piece)
                        chunks += 1
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        fail(f"HTTP {error.code}\n{detail[:800]}")
    except urllib.error.URLError as error:
        fail(f"cannot reach {url}: {error.reason}")
    total = time.monotonic() - started
    decode = total - (first_token or total)
    usage_tokens = usage.get("completion_tokens")
    completion_tokens = (
        usage_tokens
        if isinstance(usage_tokens, int) and usage_tokens > 0
        else chunks
    )
    return {
        "ttft_s": round(first_token, 3) if first_token else None,
        "total_s": round(total, 3),
        "chunks": chunks,
        "completion_tokens": completion_tokens,
        "decode_tok_s": (
            round(completion_tokens / decode, 2) if decode > 0.5 else None
        ),
        "text": "".join(text_parts),
        "usage": usage,
    }


def score(text: str, passphrases: list[str]) -> list[str]:
    upper = text.upper()
    return [p for p in passphrases if p.upper() in upper]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_API)
    parser.add_argument("--api-key", default=DEFAULT_API_KEY)
    parser.add_argument("--model", default="sparkstack-chat")
    parser.add_argument("--chars-per-token", type=float, default=4.0)
    parser.add_argument(
        "--contexts",
        default="32768,131072,262144,524288",
        help="comma separated target context sizes in tokens",
    )
    parser.add_argument("--needles", type=int, default=5)
    parser.add_argument("--depths", default="0.1,0.5,0.9")
    parser.add_argument("--warm", action="store_true", help="repeat each size once")
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", default="data/longctx-results.jsonl")
    args = parser.parse_args()

    depths = [float(d) for d in args.depths.split(",") if d.strip()]
    contexts = [int(c) for c in args.contexts.split(",") if c.strip()]
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    for target_tokens in contexts:
        rng = random.Random(args.seed + target_tokens)
        target_chars = int(target_tokens * args.chars_per_token)
        haystack, passphrases = build_haystack(
            target_chars, args.needles, depths, rng
        )
        question = (
            "\n\nList every passphrase planted in the text above, one per line, "
            "exactly as written. If there are none, answer NONE."
        )
        prompt = haystack + question
        for attempt in range(2 if args.warm else 1):
            sampler = MemSampler()
            sampler.start()
            result = stream_chat(
                args.url,
                args.model,
                prompt,
                args.max_tokens,
                args.api_key,
                args.timeout,
            )
            sampler.stop()
            found = score(result["text"], passphrases)
            row = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "model": args.model,
                "target_tokens": target_tokens,
                "approx_prompt_tokens": round(len(prompt) / args.chars_per_token),
                "attempt": "warm" if attempt else "cold",
                "needles": args.needles,
                "recall": f"{len(found)}/{len(passphrases)}",
                "missing": [p for p in passphrases if p not in found],
                "mem_available_low_gib": (
                    round(sampler.low_kib / 1024 / 1024, 1)
                    if sampler.low_kib
                    else None
                ),
                **{
                    k: result[k]
                    for k in (
                        "ttft_s",
                        "total_s",
                        "completion_tokens",
                        "decode_tok_s",
                    )
                },
                "usage": result["usage"],
                "answer_head": result["text"].strip().replace("\n", " ")[:200],
            }
            with out_path.open("a") as handle:
                handle.write(json.dumps(row) + "\n")
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
