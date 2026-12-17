#!/usr/bin/env python3
"""Create and compare embeddings with the SparkStack embeddings service."""

import argparse
import json
import math
import os
from pathlib import Path
from typing import Any

from client_support import image_part, request_json, save_text

DEFAULT_API = os.environ.get("SPARKSTACK_EMBED_URL", "http://localhost:9195")

TASK_PREFIXES = {
    "search": ("task: search result | query: ", "title: {title} | text: "),
    "qa": ("task: question answering | query: ", "title: {title} | text: "),
    "fact-checking": ("task: fact checking | query: ", "title: {title} | text: "),
    "code": ("task: code retrieval | query: ", "title: {title} | text: "),
    "classification": ("task: classification | query: ", "title: {title} | text: "),
    "clustering": ("task: clustering | query: ", "title: {title} | text: "),
    "similarity": ("task: sentence similarity | query: ", "title: {title} | text: "),
}
SYMMETRIC_TASKS = {"classification", "clustering", "similarity"}


def dot(left: list[float], right: list[float]) -> float:
    """Return the dot product of two vectors."""
    return sum(a * b for a, b in zip(left, right, strict=True))


def build_text(text: str, task: str, role: str, title: str | None = None) -> str:
    """Apply the model's task instruction prefix to a text input."""
    if task == "none":
        return text
    query_prefix, document_template = TASK_PREFIXES[task]
    if role == "query" or task in SYMMETRIC_TASKS:
        return query_prefix + text
    return document_template.format(title=title or "none") + text


def print_summary(labels: list[str], vectors: list[list[float]]) -> None:
    """Print dimensions, norms and a cosine matrix."""
    norms = [math.sqrt(dot(vector, vector)) for vector in vectors]
    rows = zip(labels, vectors, norms, strict=True)
    for index, (label, vector, norm) in enumerate(rows):
        head = ", ".join(f"{value:.3f}" for value in vector[:8])
        print(f"[{index}] {label}  dim={len(vector)} norm={norm:.3f}")
        if len(labels) == 1:
            print(f"    first 8 values: [{head}]")
    if len(vectors) < 2:
        return
    print("cosine:")
    width = 8
    header = " " * width + "".join(f"{index:>{width}}" for index in range(len(vectors)))
    print(header)
    for row, left in enumerate(vectors):
        cells = []
        for column, right in enumerate(vectors):
            denominator = norms[row] * norms[column]
            value = dot(left, right) / denominator if denominator else 0.0
            cells.append(f"{value:>{width}.3f}")
        print(f"{row:<{width}}" + "".join(cells))


def main() -> None:
    """Parse options, create embeddings and print the comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("texts", nargs="*", help="text inputs")
    parser.add_argument(
        "--document",
        action="append",
        default=[],
        help="document text added with the document prefix (repeatable)",
    )
    parser.add_argument(
        "--image",
        type=Path,
        action="append",
        default=[],
        help="image input; repeatable (media takes no prefix)",
    )
    parser.add_argument(
        "--task",
        default="search",
        choices=[*TASK_PREFIXES, "none"],
        help="EmbeddingGemma 2 task instruction (default: search; none = raw text)",
    )
    parser.add_argument(
        "--role",
        default="query",
        choices=("query", "document"),
        help="role for positional texts (default: query)",
    )
    parser.add_argument(
        "--title",
        action="append",
        default=[],
        help="document title for --role document; one per text or omit for 'none'",
    )
    parser.add_argument("--model", default="embeddinggemma-2")
    parser.add_argument("--json", action="store_true", help="print the raw response")
    parser.add_argument("--out", type=Path, help="save the raw response as JSON")
    parser.add_argument("--api", default=DEFAULT_API, help="service base URL")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("SPARKSTACK_API_KEY")
        or os.environ.get("LITELLM_MASTER_KEY"),
        help="bearer token for the LiteLLM gateway",
    )
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()

    if args.title and args.role != "document":
        parser.error("--title requires --role document")
    if args.title and len(args.title) != len(args.texts):
        parser.error("provide one --title per positional text, or omit --title")

    labels = [f'text({args.role}) "{text[:60]}"' for text in args.texts]
    inputs: list[dict[str, Any]] = []
    for index, text in enumerate(args.texts):
        title = args.title[index] if args.title else None
        prefixed = build_text(text, args.task, args.role, title)
        inputs.append({"content": [{"type": "text", "text": prefixed}]})
    for text in args.document:
        prefixed = build_text(text, args.task, "document")
        labels.append(f'text(document) "{text[:60]}"')
        inputs.append({"content": [{"type": "text", "text": prefixed}]})
    for path in args.image:
        labels.append(f"image {path.name}")
        inputs.append({"content": [image_part(path)]})
    if not inputs:
        parser.error("provide at least one text, --document or --image input")

    payload = {"model": args.model, "input": inputs}
    url = args.api.rstrip("/") + "/v1/embeddings"
    response: dict[str, Any] = request_json(
        url,
        payload=payload,
        timeout=args.timeout,
        api_key=args.api_key,
    )

    if args.out:
        save_text(args.out, json.dumps(response, indent=2) + "\n")
    if args.json:
        print(json.dumps(response, indent=2))
        return
    vectors: list[list[float]] = [item["embedding"] for item in response.get("data", [])]
    if len(vectors) != len(labels):
        raise SystemExit(f"expected {len(labels)} embeddings, got {len(vectors)}")
    print_summary(labels, vectors)
    usage: dict[str, Any] = response.get("usage") or {}
    print(f"{usage.get('prompt_tokens', '?')} input tokens")


if __name__ == "__main__":
    main()
