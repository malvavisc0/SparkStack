import hmac
import html
import ipaddress
import os
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

MAX_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5
USER_AGENT = "Mozilla/5.0 (compatible; SparkStackResearch/1.0)"
API_KEY = os.environ.get("SCRAPER_API_KEY", "")

app = FastAPI(title="SparkStack web scraper")


class ScrapeRequest(BaseModel):
    url: str
    timeout: int | None = None


def _check_auth(request: Request) -> None:
    if not API_KEY:
        return
    provided = request.headers.get("authorization", "")
    if not hmac.compare_digest(provided, f"Bearer {API_KEY}"):
        raise HTTPException(status_code=401, detail="unauthorized")


def _validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("only http and https URLs are supported")
    if parsed.username or parsed.password:
        raise ValueError("credentials in URLs are not supported")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ValueError("host did not resolve") from error
    if not infos:
        raise ValueError("host did not resolve")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("private or local addresses are blocked")


async def _fetch(url: str, timeout: float) -> tuple[str, str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": (
            "text/html,application/xhtml+xml,text/plain,text/markdown,"
            "application/json;q=0.9,*/*;q=0.1"
        ),
    }
    current = url
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, headers=headers
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            _validate_url(current)
            async with client.stream("GET", current) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("redirect without target")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise ValueError(f"upstream returned HTTP {response.status_code}")
                content_type = (
                    response.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                )
                if content_type not in (
                    "text/html",
                    "application/xhtml+xml",
                    "text/plain",
                    "text/markdown",
                    "application/json",
                ):
                    raise ValueError(
                        f"unsupported content type: {content_type or 'unknown'}"
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ValueError("page exceeds size limit")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                encoding = response.charset_encoding or "utf-8"
                try:
                    text = raw.decode(encoding, errors="replace")
                except LookupError:
                    text = raw.decode("utf-8", errors="replace")
                return content_type, text, current
    raise ValueError("too many redirects")


def _to_markdown(content_type: str, text: str) -> str:
    if content_type == "application/json":
        return f"```json\n{text}\n```"
    if content_type in ("text/plain", "text/markdown"):
        return text
    markdown = trafilatura.extract(
        text,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        favor_recall=True,
    )
    if markdown:
        return markdown
    fallback = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(fallback)).strip()


def _title(text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    return html.unescape(match.group(1)).strip() if match else ""


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v2/scrape")
@app.post("/v1/scrape")
async def scrape(request: Request, body: ScrapeRequest) -> dict:
    _check_auth(request)
    timeout_ms = min(max(body.timeout or 15000, 5000), 30000)
    try:
        content_type, text, final_url = await _fetch(
            body.url.strip(), timeout_ms / 1000.0
        )
        markdown = _to_markdown(content_type, text)
        if not markdown.strip():
            raise ValueError("no readable content extracted")
        return {
            "success": True,
            "data": {
                "markdown": markdown,
                "metadata": {
                    "title": _title(text),
                    "sourceURL": final_url,
                    "statusCode": 200,
                },
            },
        }
    except HTTPException:
        raise
    except Exception as error:
        return {"success": False, "error": str(error)}
