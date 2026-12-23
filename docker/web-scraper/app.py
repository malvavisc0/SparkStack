import asyncio
import contextlib
import hmac
import html
import io
import ipaddress
import logging
import os
import random
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
import trafilatura
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel
from pypdf import PdfReader

MAX_BYTES = 4 * 1024 * 1024
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_ATTEMPTS = min(max(int(os.environ.get("SCRAPER_MAX_ATTEMPTS", "3")), 1), 5)
RETRY_BASE_SECONDS = float(os.environ.get("SCRAPER_RETRY_BASE_SECONDS", "0.5"))
USER_AGENT = os.environ.get(
    "SCRAPER_USER_AGENT", "Mozilla/5.0 (compatible; SparkStackResearch/1.0)"
)
API_KEY = os.environ.get("SCRAPER_API_KEY", "")

LIGHTPANDA_URL = os.environ.get("LIGHTPANDA_MCP_URL", "http://10.254.251.10:9223/mcp")
LIGHTPANDA_MAX_BYTES = int(os.environ.get("LIGHTPANDA_MAX_BYTES", "500000"))
LIGHTPANDA_WAIT_UNTIL = os.environ.get("LIGHTPANDA_WAIT_UNTIL", "networkalmostidle")
LIGHTPANDA_ATTEMPTS = min(max(int(os.environ.get("LIGHTPANDA_ATTEMPTS", "2")), 1), 3)
LIGHTPANDA_BUDGET_SHARE = 0.6

READYZ_URL = os.environ.get("SCRAPER_READYZ_URL", "https://example.com/")
READYZ_TTL = float(os.environ.get("SCRAPER_READYZ_TTL", "60"))

# Any non-empty proxy variable means egress is resolved by the proxy. The local
# DNS preflight still runs unless SCRAPER_PROXY_DNS opts into letting the proxy
# resolve hostnames; in that mode the proxy is the SSRF boundary.
EGRESS_PROXY = next(
    (
        os.environ.get(name)
        for name in (
            "HTTPS_PROXY",
            "https_proxy",
            "HTTP_PROXY",
            "http_proxy",
            "ALL_PROXY",
            "all_proxy",
        )
        if os.environ.get(name)
    ),
    "",
)
PROXY_DNS = os.environ.get("SCRAPER_PROXY_DNS", "").lower() in ("1", "true", "yes")

TEXT_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "application/json",
    "text/xml",
    "application/xml",
    "application/rss+xml",
    "application/atom+xml",
)
RETRYABLE_STATUSES = (408, 425, 429, 500, 502, 503, 504)
_CREDENTIALS_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>]+")
_URL_TRAILING = ".,;:)]}"

logger = logging.getLogger("sparkstack.web-scraper")
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# One line per scrape is enough; httpx logs every request at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

app = FastAPI(title="SparkStack web scraper")

METRICS = {
    "scraper_requests_total": 0,
    "scraper_success_total": 0,
    "scraper_failure_total": 0,
    "scraper_browser_success_total": 0,
    "scraper_browser_failure_total": 0,
    "scraper_static_success_total": 0,
    "scraper_static_failure_total": 0,
}
METRICS_LOCK = threading.Lock()
READY: dict[str, object] = {"checked": None, "ok": False, "detail": "not checked"}
READY_LOCK = asyncio.Lock()


class ScrapeFailure(Exception):
    """A fetch/render failure. Transient failures are retried while time allows."""

    def __init__(
        self,
        message: str,
        *,
        transient: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.transient = transient
        self.retry_after = retry_after


class ScrapeRequest(BaseModel):
    url: str
    timeout: int | None = None
    # Debug/testing switches. require_browser surfaces the browser error instead
    # of a static fallback; force_static skips the browser entirely.
    require_browser: bool = False
    force_static: bool = False

def _count(name: str) -> None:
    with METRICS_LOCK:
        METRICS[name] += 1


def _check_auth(request: Request) -> None:
    if not API_KEY:
        return
    provided = request.headers.get("authorization", "")
    if not hmac.compare_digest(provided, f"Bearer {API_KEY}"):
        raise HTTPException(status_code=401, detail="unauthorized")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _redact_url(url: str) -> str:
    """Drop credentials, query strings and fragments before logging a URL."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return "[redacted-url]"
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))


def _scrub_urls(text: str) -> str:
    """Remove URL credentials/query strings from error messages."""

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        suffix = ""
        while raw and raw[-1] in _URL_TRAILING:
            suffix = raw[-1] + suffix
            raw = raw[:-1]
        return _redact_url(raw) + suffix

    return _CREDENTIALS_RE.sub(r"\1***@", _URL_RE.sub(replace, text))


async def _resolve(hostname: str, port: int) -> list[tuple]:
    """Resolve without blocking the event loop; retry EAI_AGAIN once or twice."""
    loop = asyncio.get_running_loop()
    for attempt in range(3):
        try:
            return await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as error:
            if error.errno != socket.EAI_AGAIN or attempt == 2:
                raise
            await asyncio.sleep(0.2 * (attempt + 1))
    raise ScrapeFailure("host did not resolve", transient=True)


async def _validate_url(url: str) -> None:
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise ScrapeFailure("invalid URL") from error
    if parsed.scheme not in ("http", "https") or not hostname:
        raise ScrapeFailure("only http and https URLs are supported")
    if parsed.username or parsed.password:
        raise ScrapeFailure("credentials in URLs are not supported")
    if _is_ip_literal(hostname):
        if not ipaddress.ip_address(hostname).is_global:
            raise ScrapeFailure("private or local addresses are blocked")
        return
    if EGRESS_PROXY and PROXY_DNS:
        # Explicit opt-in for split-horizon DNS: the proxy resolves the name
        # and must enforce destination egress itself.
        logger.info("dns: deferring %s to the egress proxy", hostname)
        return
    try:
        infos = await _resolve(hostname, port)
    except socket.gaierror as error:
        raise ScrapeFailure(
            "host did not resolve", transient=error.errno == socket.EAI_AGAIN
        ) from error
    if not infos:
        raise ScrapeFailure("host did not resolve", transient=True)
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ScrapeFailure("private or local addresses are blocked")


async def _with_retries(deadline: float, label: str, operation) -> tuple:
    last: ScrapeFailure | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if deadline - time.monotonic() <= 0.2:
            raise ScrapeFailure("scraper timed out", transient=True) from last
        try:
            return await operation()
        except ScrapeFailure as error:
            last = error
            if not error.transient or attempt >= MAX_ATTEMPTS:
                raise
            delay = error.retry_after or RETRY_BASE_SECONDS * 2 ** (attempt - 1)
            delay += random.uniform(0, 0.25)
            delay = min(delay, max(deadline - time.monotonic() - 0.2, 0.0))
            if delay <= 0:
                raise
            logger.warning(
                "%s: attempt %d/%d failed (%s); retrying in %.2fs",
                label,
                attempt,
                MAX_ATTEMPTS,
                _scrub_urls(str(error)),
                delay,
            )
            await asyncio.sleep(delay)
    raise last or ScrapeFailure("scraper timed out", transient=True)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if value.isdigit():
        return float(value)
    return None


async def _fetch(url: str, timeout: float) -> tuple[str, bytes, str]:
    """Fetch a URL and return (content_type, raw bytes, final_url)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": (
            "text/html,application/xhtml+xml,text/plain,text/markdown,"
            "application/pdf,application/json;q=0.9,*/*;q=0.1"
        ),
        "Accept-Language": "en-US,en;q=0.8",
    }
    current = url
    # trust_env defaults to True, so HTTP(S)_PROXY/NO_PROXY are honored.
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
        follow_redirects=False,
        headers=headers,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        http2=True,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await _validate_url(current)
            try:
                async with client.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise ScrapeFailure("redirect without target")
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        raise ScrapeFailure(
                            f"upstream returned HTTP {response.status_code}",
                            transient=response.status_code in RETRYABLE_STATUSES,
                            retry_after=_retry_after(response),
                        )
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
                        raise ScrapeFailure(
                            f"unsupported content type: {content_type or 'unknown'}"
                        )
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise ScrapeFailure("page exceeds size limit")
                        chunks.append(chunk)
                    return content_type, b"".join(chunks), current
            except httpx.TransportError as error:
                raise ScrapeFailure(
                    f"network error: {error.__class__.__name__}: {error}",
                    transient=True,
                ) from error
    raise ScrapeFailure("too many redirects")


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
        raise ScrapeFailure(f"PDF text extraction failed: {error}") from error


def _to_markdown(content_type: str, raw: bytes) -> tuple[str, str]:
    """Return (markdown, title) for the fetched content."""
    if content_type == "application/pdf":
        text, title = _pdf_to_text(raw)
        if not text:
            raise ScrapeFailure("PDF contains no extractable text (scanned image?)")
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
    if content_type in (
        "text/xml",
        "application/xml",
        "application/rss+xml",
        "application/atom+xml",
    ):
        return f"```xml\n{text}\n```", ""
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


async def _lightpanda_once(url: str, deadline: float) -> tuple[str, str, str]:
    """Render a page in the Lightpanda browser. Returns (markdown, title, final_url)."""

    def remaining() -> float:
        return deadline - time.monotonic()

    # trust_env=False: the browser MCP is an internal service and must never be
    # routed through the egress proxy, even if NO_PROXY is incomplete.
    async with httpx.AsyncClient(
        timeout=max(remaining(), 1.0), trust_env=False
    ) as client:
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
            raise ScrapeFailure("browser did not return a session", transient=True)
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
                raise ScrapeFailure(
                    f"browser navigation failed: {_tool_text(goto)}", transient=True
                )
            info = goto_result.get("structuredContent") or {}
            status = int(info.get("httpStatus") or 0)
            if status >= 400:
                raise ScrapeFailure(
                    f"upstream returned HTTP {status}",
                    transient=status in RETRYABLE_STATUSES,
                )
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
                raise ScrapeFailure(
                    f"browser extraction failed: {_tool_text(extracted)}",
                    transient=True,
                )
            markdown = _tool_text(extracted)
            if not markdown.strip():
                raise ScrapeFailure(
                    "browser extracted no readable content", transient=True
                )
            return markdown, str(info.get("title") or ""), str(info.get("url") or url)
        finally:
            with contextlib.suppress(Exception):
                await client.request(
                    "DELETE",
                    LIGHTPANDA_URL,
                    headers={"mcp-session-id": session},
                    timeout=10,
                )


async def _lightpanda_render(url: str, deadline: float) -> tuple[str, str, str]:
    last: ScrapeFailure | None = None
    for attempt in range(1, LIGHTPANDA_ATTEMPTS + 1):
        if deadline - time.monotonic() <= 0.5:
            raise last or ScrapeFailure("browser timed out", transient=True)
        try:
            return await _lightpanda_once(url, deadline)
        except ScrapeFailure as error:
            last = error
            if not error.transient or attempt >= LIGHTPANDA_ATTEMPTS:
                raise
            logger.warning(
                "browser: attempt %d/%d failed (%s)",
                attempt,
                LIGHTPANDA_ATTEMPTS,
                _scrub_urls(str(error)),
            )
            await asyncio.sleep(
                min(0.3 * attempt, max(deadline - time.monotonic(), 0.0))
            )
        except httpx.HTTPError as error:
            last = ScrapeFailure(
                f"browser request error: {error.__class__.__name__}: {error}",
                transient=True,
            )
            if attempt >= LIGHTPANDA_ATTEMPTS:
                raise last from error
            logger.warning(
                "browser: attempt %d/%d failed (%s)",
                attempt,
                LIGHTPANDA_ATTEMPTS,
                _scrub_urls(str(last)),
            )
            await asyncio.sleep(
                min(0.3 * attempt, max(deadline - time.monotonic(), 0.0))
            )
    raise last or ScrapeFailure("browser failed", transient=True)


async def _probe_egress() -> tuple[bool, str]:
    route = "proxy" if EGRESS_PROXY else "direct"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8.0), follow_redirects=True
        ) as client:
            response = await client.get(
                READYZ_URL, headers={"User-Agent": USER_AGENT}
            )
        ok = response.status_code < 400
        return ok, f"HTTP {response.status_code} ({route})"
    except Exception as error:
        return False, f"{error.__class__.__name__}: {_scrub_urls(str(error))} ({route})"


def _ready_is_stale(now: float) -> bool:
    checked = READY["checked"]
    return not isinstance(checked, (int, float)) or now - checked > READYZ_TTL


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(response: Response) -> dict:
    if _ready_is_stale(time.monotonic()):
        async with READY_LOCK:
            if _ready_is_stale(time.monotonic()):
                ok, detail = await _probe_egress()
                READY.update(checked=time.monotonic(), ok=ok, detail=detail)
    payload = {
        "status": "ok" if READY["ok"] else "degraded",
        "egress": {"proxy": bool(EGRESS_PROXY), "detail": READY["detail"]},
    }
    if not READY["ok"]:
        response.status_code = 503
    return payload


@app.get("/metrics")
async def metrics() -> Response:
    with METRICS_LOCK:
        snapshot = dict(METRICS)
    lines = [
        "# HELP sparkstack_scraper_ready Whether the last egress probe succeeded.",
        "# TYPE sparkstack_scraper_ready gauge",
        f"sparkstack_scraper_ready {1 if READY['ok'] else 0}",
    ]
    for name, value in snapshot.items():
        lines.extend(
            [
                f"# HELP sparkstack_{name} SparkStack web-scraper counter.",
                f"# TYPE sparkstack_{name} counter",
                f"sparkstack_{name} {value}",
            ]
        )
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.post("/v2/scrape")
@app.post("/v1/scrape")
async def scrape(request: Request, body: ScrapeRequest) -> dict:
    _check_auth(request)
    _count("scraper_requests_total")
    timeout_ms = min(max(body.timeout or 20000, 5000), 30000)
    deadline = time.monotonic() + timeout_ms / 1000.0
    started = time.monotonic()
    url = body.url.strip()
    failures: list[str] = []
    try:
        if body.require_browser and body.force_static:
            raise ScrapeFailure("require_browser and force_static are mutually exclusive")
        await _validate_url(url)
        markdown = ""
        title = ""
        final_url = url
        path = ""
        if not _is_pdf_url(url) and not body.force_static:
            budget = deadline - time.monotonic()
            browser_deadline = time.monotonic() + max(
                budget * LIGHTPANDA_BUDGET_SHARE, min(budget, 3.0)
            )
            try:
                markdown, title, final_url = await _lightpanda_render(
                    url, browser_deadline
                )
                path = "browser"
                _count("scraper_browser_success_total")
            except Exception as error:
                failures.append(f"browser: {_scrub_urls(str(error))}")
                _count("scraper_browser_failure_total")
                logger.warning(
                    "browser render failed for %s: %s",
                    _redact_url(url),
                    _scrub_urls(str(error)),
                )
                markdown = ""
        if not markdown.strip() and not body.require_browser:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ScrapeFailure("scraper timed out", transient=True)
            try:
                content_type, raw, final_url = await _with_retries(
                    deadline,
                    "static",
                    lambda: _fetch(url, max(deadline - time.monotonic(), 1.0)),
                )
                markdown, title = _to_markdown(content_type, raw)
                if not title and content_type != "application/pdf":
                    html_text = raw.decode("utf-8", errors="replace")
                    title = _title(html_text)
                path = "static"
                _count("scraper_static_success_total")
            except Exception as error:
                failures.append(f"static: {_scrub_urls(str(error))}")
                _count("scraper_static_failure_total")
                logger.warning(
                    "static fetch failed for %s: %s",
                    _redact_url(url),
                    _scrub_urls(str(error)),
                )
                markdown = ""
        if not markdown.strip():
            detail = "; ".join(failures) or "no readable content extracted"
            raise ScrapeFailure(f"no readable content extracted ({detail})")
        _count("scraper_success_total")
        logger.info(
            "scraped %s in %.2fs via %s",
            _redact_url(final_url),
            time.monotonic() - started,
            path or "browser",
        )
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
        _count("scraper_failure_total")
        logger.warning(
            "scrape failed for %s after %.2fs: %s",
            _redact_url(url),
            time.monotonic() - started,
            _scrub_urls(str(error)),
        )
        return {"success": False, "error": _scrub_urls(str(error))}
