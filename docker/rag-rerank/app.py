"""Proxy RAG API requests and rerank /query results with the local reranker."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response

RAG_BACKEND = os.environ.get("RAG_BACKEND", "http://rag_api:8000").rstrip("/")
RERANK_URL = os.environ.get("RERANK_URL", "http://reranker:8080/v1/rerank")
RERANK_MODEL = os.environ.get("RERANK_MODEL", "qwen3-reranker")
TIMEOUT = float(os.environ.get("RAG_PROXY_TIMEOUT", "300"))
HOP_HEADERS = {
    "host",
    "content-length",
    "connection",
    "transfer-encoding",
    "accept-encoding",
}

app = FastAPI(title="SparkStack RAG rerank proxy", version="1.0")


async def rerank_pairs(
    query: str,
    pairs: list[Any],
    client: httpx.AsyncClient,
) -> list[Any]:
    documents: list[str] = []
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], dict):
            return pairs
        content = pair[0].get("page_content")
        if not isinstance(content, str):
            return pairs
        documents.append(content)
    if len(documents) < 2:
        return pairs
    try:
        response = await client.post(
            RERANK_URL,
            json={"model": RERANK_MODEL, "query": query, "documents": documents},
            timeout=60,
        )
        response.raise_for_status()
        results = response.json().get("results") or []
        scores = {int(item["index"]): float(item["relevance_score"]) for item in results}
        if len(scores) != len(pairs):
            return pairs
        reranked = [
            [pair[0], round(1.0 - scores[index], 6)] for index, pair in enumerate(pairs)
        ]
        reranked.sort(key=lambda item: item[1])
        return reranked
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return pairs


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def proxy(path: str, request: Request) -> Response:
    body = await request.body()
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in HOP_HEADERS
    }
    url = RAG_BACKEND + "/" + path
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.request(
            request.method,
            url,
            content=body,
            headers=headers,
            params=request.query_params,
        )
        content = response.content
        media_type = response.headers.get("content-type")
        if (
            path in ("query", "query-multiple")
            and request.method == "POST"
            and response.status_code == 200
        ):
            try:
                payload = json.loads(body)
                query = str(payload.get("query") or "")
                data = response.json()
                if path == "query" and isinstance(data, list):
                    content = json.dumps(await rerank_pairs(query, data, client)).encode()
                elif path == "query-multiple" and isinstance(data, dict):
                    for key, value in data.items():
                        if isinstance(value, list):
                            data[key] = await rerank_pairs(query, value, client)
                    content = json.dumps(data).encode()
                media_type = "application/json"
            except (ValueError, TypeError):
                pass
    return Response(
        content=content,
        status_code=response.status_code,
        media_type=media_type,
        headers={
            key: value
            for key, value in response.headers.items()
            if key.lower() in {"x-request-id", "cache-control"}
        },
    )
