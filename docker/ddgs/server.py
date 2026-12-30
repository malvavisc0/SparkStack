"""SearXNG-compatible web search shim.

Primary source is the local SearXNG container; if it returns nothing or is
down, the shim falls back to the pure-Python `ddgs` library. Callers speak
GET /search?q=...&format=json and get results[{title,url,content}].
ddgs results are title/href/body; this adapter maps them and explicitly passes
the SparkStack outbound proxy to ddgs.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
import urllib.request
from typing import Any

from ddgs import DDGS
from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sparkstack-ddgs")

PROXY = (
    os.environ.get("DDGS_PROXY")
    or os.environ.get("SPARKSTACK_OUTBOUND_PROXY")
    or os.environ.get("HTTPS_PROXY")
    or os.environ.get("HTTP_PROXY")
    or ""
).strip() or None
# Empty *_PROXY env vars make primp (ddgs' HTTP client) fail with "empty host";
# strip them when running direct.
if not PROXY:
    for _k in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "DDGS_PROXY",
    ):
        os.environ.pop(_k, None)
TIMEOUT = int(os.environ.get("DDGS_TIMEOUT", "12"))
DEFAULT_BACKENDS = os.environ.get(
    "DDGS_BACKENDS", "startpage,brave,duckduckgo,mojeek,wikipedia,grokipedia"
)
PRIMARY_URL = os.environ.get("SEARXNG_PRIMARY_URL", "http://searxng:8080").strip().rstrip("/")


def redact_proxy(url: str | None) -> str:
    if not url:
        return "direct"
    return re.sub(r"://([^/@]+@)?", r"://<redacted>@", url, count=1)


app = FastAPI(title="SparkStack DDGS search shim")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "proxy": bool(PROXY), "timeout": TIMEOUT}


@app.get("/search")
def search(
    q: str = Query("", description="search query"),
    format: str = "json",
    language: str = "en",
    safesearch: str = "1",
    pageno: int = 1,
    time_range: str | None = None,
    engines: str | None = None,
    max_results: int = Query(10, ge=1, le=50),
) -> JSONResponse:
    query = (q or "").strip()
    if not query:
        return JSONResponse({"query": q, "results": [], "unresponsive_engines": []})

    fetch_n = max_results

    results: list[dict[str, Any]] = []
    errors: list[str] = []

    # Primary: local SearXNG (direct). Falls back to ddgs backends when
    # SearXNG is down or returns nothing (e.g. engines blocked / proxy outage),
    # keeping web search useful.
    if PRIMARY_URL:
        try:
            qs = urllib.parse.urlencode(
                {
                    "q": query,
                    "format": "json",
                    "language": language,
                    "safesearch": safesearch,
                }
            )
            req = urllib.request.Request(
                f"{PRIMARY_URL}/search?{qs}",
                headers={"Accept": "application/json"},
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=max(5, TIMEOUT)) as resp:
                payload = json.load(resp)
            results = [
                {
                    "title": r.get("title") or "",
                    "url": r.get("url") or "",
                    "content": r.get("content") or "",
                    "engine": "searxng",
                }
                for r in payload.get("results", [])
                if str(r.get("url") or "").startswith(("http://", "https://"))
            ]
        except Exception as exc:
            message = redact_proxy(f"{type(exc).__name__}: {exc}")
            errors.append(f"searxng: {message}")
            log.warning("searxng primary failed: %s", message)

    if not results:
        # LibreChat sends its SearXNG engine list (bing, dogpile, ...), which ddgs
        # does not support; use our configured ddgs backends unless explicitly asked.
        use_client_engines = os.environ.get("DDGS_USE_CLIENT_ENGINES") == "1"
        backend = engines if use_client_engines and engines else DEFAULT_BACKENDS
        region = "us-en"
        if language and language not in ("all", "en"):
            region = language if "-" in language else f"{language}-{language}"
        # ddgs: off|moderate|on; SearXNG: 0|1|2
        safe = {"0": "off", "1": "moderate", "2": "on"}.get(str(safesearch), "moderate")
        timelimit = time_range if time_range in ("d", "w", "m", "y") else None
        try:
            with DDGS(proxy=PROXY, timeout=TIMEOUT) as ddgs:
                raw = ddgs.text(
                    query,
                    region=region,
                    safesearch=safe,
                    timelimit=timelimit,
                    max_results=fetch_n,
                    backend=backend,
                )
            results = [
                {
                    "title": r.get("title") or "",
                    "url": r.get("href") or r.get("url") or "",
                    "content": r.get("body") or r.get("snippet") or "",
                    "engine": "ddgs-fallback",
                }
                for r in raw
                if str(r.get("href") or r.get("url") or "").startswith(("http://", "https://"))
            ]
            if results:
                log.info(
                    "searxng empty/failed for %r; ddgs fallback returned %d results",
                    query,
                    len(results),
                )
        except Exception as exc:  # ddgs raises several timeout/request exception types
            message = redact_proxy(f"{type(exc).__name__}: {exc}")
            errors.append(f"{backend}: {message}")
            log.warning("ddgs fallback attempt %s failed: %s", backend, message)

    if not results and errors:
        log.warning("all search attempts failed for %r: %s", query, " | ".join(errors))

    return JSONResponse(
        {
            "query": query,
            "number_of_results": len(results),
            "results": results[:max_results],
            "answers": [],
            "unresponsive_engines": errors,
        }
    )
