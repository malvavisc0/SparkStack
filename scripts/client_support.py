"""Shared HTTP, media and error helpers for the SparkStack clients."""

import base64
import json
import mimetypes
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NoReturn


def fail(message: str) -> NoReturn:
    """Exit with a clear error message."""
    raise SystemExit(message)


def send_request(
    url: str,
    request: urllib.request.Request,
    timeout: float,
) -> bytes:
    """Send a prepared request and return the raw response body."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise SystemExit(f"HTTP {error.code} from {url}\n{detail[:1000]}") from error
    except urllib.error.URLError as error:
        raise SystemExit(f"cannot reach {url}: {error.reason}") from error
    except TimeoutError as error:
        raise SystemExit(f"request to {url} timed out") from error


def save_bytes(path: Path, data: bytes) -> None:
    """Write bytes to a path, creating parent directories."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as error:
        raise SystemExit(f"cannot write {path}: {error}") from error


def save_text(path: Path, text: str) -> None:
    """Write text to a path, creating parent directories."""
    save_bytes(path, text.encode("utf-8"))


def auth_headers(api_key: str | None = None) -> dict[str, str]:
    """Authorization headers for services that require a bearer token."""
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}


def request_bytes(
    url: str,
    *,
    payload: Mapping[str, Any] | None = None,
    timeout: float = 600,
    method: str = "POST",
    api_key: str | None = None,
) -> bytes:
    """Send a JSON request or a plain request and return the raw body."""
    data = None
    headers: dict[str, str] = auth_headers(api_key)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return send_request(url, request, timeout)


def request_json(
    url: str,
    *,
    payload: Mapping[str, Any] | None = None,
    timeout: float = 600,
    method: str = "POST",
    api_key: str | None = None,
) -> Any:
    """Send a request and decode its JSON response."""
    body = request_bytes(
        url, payload=payload, timeout=timeout, method=method, api_key=api_key
    )
    return json.loads(body)


def file_url(path: Path, default_mime: str = "application/octet-stream") -> str:
    """Return a data URL for any file."""
    mime = mimetypes.guess_type(path.name)[0] or default_mime
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SystemExit(f"cannot read {path}: {error}") from error
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_url(path: Path) -> str:
    """Return a data URL for an image file."""
    return file_url(path, "image/png")


def image_part(path: Path) -> dict[str, Any]:
    """Return an OpenAI-compatible image content part."""
    return {"type": "image_url", "image_url": {"url": image_url(path)}}


def multipart(
    fields: Mapping[str, str | int | None],
    file_path: Path,
) -> tuple[bytes, str]:
    """Build a multipart body with one file part."""
    boundary = uuid.uuid4().hex
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", file_path.name) or "upload"
    chunks: list[bytes] = []
    for name, value in fields.items():
        if value is None:
            continue
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f"\r\n\r\n{value}\r\n".encode()
        )
    mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    chunks.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{safe_name}"\r\nContent-Type: {mime}\r\n\r\n'.encode()
    )
    try:
        chunks.append(file_path.read_bytes())
    except OSError as error:
        raise SystemExit(f"cannot read {file_path}: {error}") from error
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), boundary


def request_multipart_json(
    url: str,
    fields: Mapping[str, str | int | None],
    file_path: Path,
    timeout: float = 600,
    api_key: str | None = None,
) -> Any:
    """Upload a file with multipart fields and decode a JSON response."""
    body, boundary = multipart(fields, file_path)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    headers.update(auth_headers(api_key))
    request = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method="POST",
    )
    return json.loads(send_request(url, request, timeout))
