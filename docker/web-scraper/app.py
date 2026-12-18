import contextlib
import hmac
import html
import io
import ipaddress
import os
import re
import socket
import time
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from pypdf import PdfReader

MAX_BYTES = 4 * 1024 * 1024
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
USER_AGENT = "Mozilla/5.0 (compatible; SparkStackResearch/1.0)"
API_KEY = os.environ.get("SCRAPER_API_KEY", "")

LIGHTPANDA_URL = os.environ.get("LIGHTPANDA_MCP_URL", "http://10.254.251.10:9223/mcp")
LIGHTPANDA_MAX_BYTES = int(os.environ.get("LIGHTPANDA_MAX_BYTES", "500000"))
LIGHTPANDA_WAIT_UNTIL = os.environ.get("LIGHTPANDA_WAIT_UNTIL", "networkalmostidle")
LIGHTPANDA_BUDGET_SHARE = 0.6

TEXT_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "application/json",
)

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


async def _fetch(url: str, timeout: float) -> tuple[str, bytes, str]:
    """Fetch a URL and return (content_type, raw bytes, final_url)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": (
            "text/html,application/xhtml+xml,text/plain,text/markdown,"
            "application/pdf,application/json;q=0.9,*/*;q=0.1"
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
                if content_type == "application/pdf":
                    limit = MAX_PDF_BYTES
                elif content_type in TEXT_CONTENT_TYPES:
                    limit = MAX_BYTES
                else:
                    raise ValueError(
                        f"unsupported content type: {content_type or 'unknown'}"
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > limit:
                        raise ValueError("page exceeds size limit")
                    chunks.append(chunk)
                return content_type, b"".join(chunks), current
    raise ValueError("too many redirects")


def _pdf_to_text(data: bytes) -> tuple[str, str]:
    """Extract title and text from a PDF. Returns ("", "") when unreadable."""
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n\n".join(pages).strip()
        title = ""
        if reader.metadata is not None:
            metadata_title = str(reader.metadata.title or "").strip()
            if metadata_title and metadata_title.lower() != "none":
                title = metadata_title
        return text, title
    except Exception as error:
        raise ValueError(f"PDF text extraction failed: {error}") from error


def _to_markdown(content_type: str, raw: bytes) -> tuple[str, str]:
    """Return (markdown, title) for the fetched content."""
    if content_type == "application/pdf":
        text, title = _pdf_to_text(raw)
        if not text:
            raise ValueError("PDF contains no extractable text (scanned image?)")
        header = f"# {title}\n\n" if title else ""
        note = "[extracted from PDF; page layout is not preserved]"
        return f"{header}{text}\n\n{note}", title
    encoding_probe = raw[:4096]
    for encoding in ("utf-8", "latin-1"):
        try:
            encoding_probe.decode(encoding)
            text = raw.decode(encoding, errors="replace")
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - latin-1 never fails
        text = raw.decode("utf-8", errors="replace")
    if content_type == "application/json":
        return f"```json\n{text}\n```", ""
    if content_type in ("text/plain", "text/markdown"):
        return text, ""
    markdown = trafilatura.extract(
        text,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        favor_recall=True,
    )
    if markdown:
        return markdown, ""
    fallback = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(fallback)).strip(), ""


def _title(text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    return html.unescape(match.group(1)).strip() if match else ""


def _is_pdf_url(url: str) -> bool:
    return urlparse(url).path.lower().endswith(".pdf")


def _tool_text(message: dict) -> str:
    result = message.get("result") or {}
    content = result.get("content") or []
    return str(content[0].get("text", "")) if content else ""


async def _mcp_call(
    client: httpx.AsyncClient, payload: dict, session: str = ""
) -> tuple[dict, httpx.Headers]:
    headers = {"Content-Type": "application/json"}
    if session:
        headers["mcp-session-id"] = session
    response = await client.post(LIGHTPANDA_URL, json=payload, headers=headers)
    response.raise_for_status()
    return response.json(), response.headers


async def _lightpanda_render(
    url: str, deadline: float
) -> tuple[str, str, str]:
    """Render a page in the Lightpanda browser. Returns (markdown, title, final_url)."""

    def remaining() -> float:
        return deadline - time.monotonic()

    async with httpx.AsyncClient(timeout=max(remaining(), 1.0)) as client:
        _, init_headers = await _mcp_call(
            client,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {
                        "name": "sparkstack-web-scraper",
                        "version": "1.0",
                    },
                },
            },
        )
        session = init_headers.get("mcp-session-id", "")
        if not session:
            raise ValueError("browser did not return a session")
        try:
            goto, _ = await _mcp_call(
                client,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "goto",
                        "arguments": {
                            "url": url,
                            "waitUntil": LIGHTPANDA_WAIT_UNTIL,
                            "timeout": int(max(remaining(), 1.0) * 800),
                        },
                    },
                },
                session,
            )
            goto_result = goto.get("result") or {}
            if goto_result.get("isError"):
                raise ValueError(_tool_text(goto) or "browser navigation failed")
            info = goto_result.get("structuredContent") or {}
            status = int(info.get("httpStatus") or 0)
            if status >= 400:
                raise ValueError(f"upstream returned HTTP {status}")
            extracted, _ = await _mcp_call(
                client,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "markdown",
                        "arguments": {
                            "maxBytes": LIGHTPANDA_MAX_BYTES,
                            "strip": {"shell": True, "clutter": True},
                        },
                    },
                },
                session,
            )
            extracted_result = extracted.get("result") or {}
            if extracted_result.get("isError"):
                raise ValueError(_tool_text(extracted) or "browser extraction failed")
            markdown = _tool_text(extracted)
            if not markdown.strip():
                raise ValueError("browser extracted no readable content")
            return markdown, str(info.get("title") or ""), str(info.get("url") or url)
        finally:
            with contextlib.suppress(Exception):
                await client.request(
                    "DELETE",
                    LIGHTPANDA_URL,
                    headers={"mcp-session-id": session},
                    timeout=10,
                )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v2/scrape")
@app.post("/v1/scrape")
async def scrape(request: Request, body: ScrapeRequest) -> dict:
    _check_auth(request)
    timeout_ms = min(max(body.timeout or 15000, 5000), 30000)
    deadline = time.monotonic() + timeout_ms / 1000.0
    url = body.url.strip()
    try:
        _validate_url(url)
        markdown = ""
        title = ""
        final_url = url
        if not _is_pdf_url(url):
            budget = deadline - time.monotonic()
            browser_deadline = time.monotonic() + max(
                budget * LIGHTPANDA_BUDGET_SHARE, min(budget, 3.0)
            )
            try:
                markdown, title, final_url = await _lightpanda_render(
                    url, browser_deadline
                )
            except Exception:
                markdown = ""
        if not markdown:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("scraper timed out")
            content_type, raw, final_url = await _fetch(url, remaining)
            markdown, title = _to_markdown(content_type, raw)
            if not title and content_type != "application/pdf":
                html_text = raw.decode("utf-8", errors="replace")
                title = _title(html_text)
        if not markdown.strip():
            raise ValueError("no readable content extracted")
        return {
            "success": True,
            "data": {
                "markdown": markdown,
                "metadata": {
                    "title": title,
                    "sourceURL": final_url,
                    "statusCode": 200,
                },
            },
        }
    except HTTPException:
        raise
    except Exception as error:
        return {"success": False, "error": str(error)}
