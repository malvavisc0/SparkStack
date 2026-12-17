import asyncio
import contextlib
import hashlib
import os
import posixpath
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

DATA_DIR = Path("/mnt/data")
TMP_ROOT = Path("/tmp/codeapi")
CODE_TIMEOUT = int(os.environ.get("CODE_EXEC_TIMEOUT", "60"))
MAX_UPLOAD_BYTES = int(os.environ.get("CODE_MAX_UPLOAD_MB", "30")) * 1024 * 1024
MAX_ARTIFACT_BYTES = int(os.environ.get("CODE_MAX_ARTIFACT_MB", "25")) * 1024 * 1024
MAX_OUTPUT_CHARS = 64 * 1024
STORAGE_TTL_SECONDS = 23 * 60 * 60

UPLOADS: dict[str, dict[str, dict[str, Any]]] = {}
RUN_LOCK = asyncio.Lock()
app = FastAPI(title="SparkStack Code Interpreter", version="1.0.0")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prune_uploads() -> None:
    cutoff = datetime.now(timezone.utc).timestamp() - STORAGE_TTL_SECONDS
    for session_id in list(UPLOADS):
        files = UPLOADS[session_id]
        for file_id in list(files):
            if files[file_id]["created"] < cutoff:
                del files[file_id]
        if not files:
            del UPLOADS[session_id]


def _safe_relpath(name: str | None, default: str = "file") -> str:
    raw = (name or default).replace("\\", "/")
    normalized = posixpath.normpath(raw).lstrip("/")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return default
    return "/".join(parts)


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + "\n[output truncated]"


def _clear_data_dir() -> None:
    if not DATA_DIR.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    for child in DATA_DIR.iterdir():
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        except OSError:
            pass


def _set_limits() -> None:
    cpu = CODE_TIMEOUT + 2
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _stage_inputs(files: Any) -> dict[str, str]:
    initial: dict[str, str] = {}
    if not isinstance(files, list):
        return initial
    for entry in files:
        if not isinstance(entry, dict):
            continue
        file_id = entry.get("id") or entry.get("file_id") or entry.get("fileId")
        session_id = (
            entry.get("storage_session_id")
            or entry.get("session_id")
            or entry.get("sessionId")
        )
        if not isinstance(file_id, str) or not isinstance(session_id, str):
            continue
        stored = UPLOADS.get(session_id, {}).get(file_id)
        if not stored:
            continue
        relative = _safe_relpath(entry.get("name") or stored["name"], stored["name"])
        destination = DATA_DIR / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(stored["data"])
        initial[relative] = _sha256(destination)
    return initial


def _collect_artifacts(
    initial_hashes: dict[str, str], session_id: str
) -> list[dict[str, str]]:
    artifacts: list[dict[str, str]] = []
    stored_session: dict[str, dict[str, Any]] = {}
    for path in sorted(DATA_DIR.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(DATA_DIR).as_posix()
        if relative in initial_hashes and initial_hashes[relative] == _sha256(path):
            continue
        size = path.stat().st_size
        if size > MAX_ARTIFACT_BYTES:
            continue
        data = path.read_bytes()
        file_id = uuid.uuid4().hex
        stored_session[file_id] = {
            "name": relative,
            "data": data,
            "lastModified": _now_iso(),
            "created": datetime.now(timezone.utc).timestamp(),
        }
        artifacts.append(
            {
                "id": file_id,
                "name": relative,
                "storage_session_id": session_id,
            }
        )
    if stored_session:
        UPLOADS[session_id] = stored_session
    return artifacts


def _execute(
    lang: str, code: str, args: list[str], files: Any
) -> dict[str, Any]:
    lang = lang.strip().lower()
    if lang in ("python", "python3"):
        lang = "py"
    if lang in ("sh", "shell"):
        lang = "bash"
    session_id = uuid.uuid4().hex
    if lang not in ("py", "bash"):
        return {
            "stdout": "",
            "stderr": f"Language '{lang}' is not installed. Supported: py, bash.",
            "session_id": session_id,
            "files": [],
        }
    workspace = Path(tempfile.mkdtemp(prefix="run-", dir=str(TMP_ROOT)))
    initial: dict[str, str] = {}
    try:
        _clear_data_dir()
        initial = _stage_inputs(files)
        tmp_dir = workspace / "tmp"
        mpl_dir = workspace / "mpl"
        home_dir = workspace / "home"
        for directory in (tmp_dir, mpl_dir, home_dir):
            directory.mkdir(parents=True, exist_ok=True)
        script = workspace / ("run.py" if lang == "py" else "run.sh")
        script.write_text(code, encoding="utf-8")
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(home_dir),
            "TMPDIR": str(tmp_dir),
            "MPLCONFIGDIR": str(mpl_dir),
            "MPLBACKEND": "Agg",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "OPENBLAS_NUM_THREADS": "2",
            "OMP_NUM_THREADS": "2",
            "MKL_NUM_THREADS": "2",
            "NUMEXPR_NUM_THREADS": "2",
        }
        command = (
            [sys.executable, str(script), *args]
            if lang == "py"
            else ["bash", str(script), *args]
        )
        process = subprocess.Popen(
            command,
            cwd=str(DATA_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            preexec_fn=_set_limits,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=CODE_TIMEOUT)
            returncode = process.returncode
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            stdout, stderr = process.communicate()
            stderr = f"{stderr}\nExecution timed out after {CODE_TIMEOUT} seconds."
            returncode = -1
        stdout = _truncate(stdout or "")
        stderr = _truncate(stderr or "")
        artifacts: list[dict[str, str]] = []
        if returncode == 0:
            artifacts = _collect_artifacts(initial, session_id)
        elif not stderr.strip():
            stderr = f"Process exited with code {returncode}"
        return {
            "stdout": stdout,
            "stderr": stderr,
            "session_id": session_id,
            "files": artifacts,
        }
    finally:
        _clear_data_dir()
        shutil.rmtree(workspace, ignore_errors=True)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "code-interpreter"}


@app.post("/exec")
async def exec_code(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as error:
        raise HTTPException(400, "invalid JSON body") from error
    if not isinstance(payload, dict):
        raise HTTPException(400, "invalid exec payload")
    lang = str(payload.get("lang") or "py")
    code = payload.get("code")
    if not isinstance(code, str) or not code.strip():
        raise HTTPException(400, "code is required")
    if len(code) > 256 * 1024:
        raise HTTPException(400, "code is too large")
    raw_args = payload.get("args") or []
    args = [str(item) for item in raw_args] if isinstance(raw_args, list) else []
    inputs = payload.get("files")
    async with RUN_LOCK:
        _prune_uploads()
        result = await asyncio.to_thread(_execute, lang, code, args, inputs)
    return result


@app.post("/upload")
async def upload_file(
    file: Annotated[UploadFile, File()],
    kind: Annotated[str | None, Form()] = None,
    id: Annotated[str | None, Form()] = None,
    version: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    del kind, id, version
    _prune_uploads()
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file exceeds upload size limit")
    session_id = uuid.uuid4().hex
    file_id = uuid.uuid4().hex
    filename = _safe_relpath(file.filename, "file")
    UPLOADS[session_id] = {
        file_id: {
            "name": filename,
            "data": data,
            "lastModified": _now_iso(),
            "created": datetime.now(timezone.utc).timestamp(),
        }
    }
    return {
        "message": "success",
        "storage_session_id": session_id,
        "files": [{"fileId": file_id, "filename": filename}],
    }


@app.post("/upload/batch")
async def upload_batch(
    file: Annotated[list[UploadFile], File()],
    kind: Annotated[str | None, Form()] = None,
    id: Annotated[str | None, Form()] = None,
    version: Annotated[str | None, Form()] = None,
    read_only: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    del kind, id, version, read_only
    _prune_uploads()
    session_id = uuid.uuid4().hex
    stored: dict[str, dict[str, Any]] = {}
    responses: list[dict[str, Any]] = []
    failed = 0
    for upload in file:
        data = await upload.read()
        if len(data) > MAX_UPLOAD_BYTES:
            failed += 1
            responses.append(
                {
                    "status": "error",
                    "filename": upload.filename or "file",
                    "error": "file too large",
                }
            )
            continue
        file_id = uuid.uuid4().hex
        filename = _safe_relpath(upload.filename, "file")
        stored[file_id] = {
            "name": filename,
            "data": data,
            "lastModified": _now_iso(),
            "created": datetime.now(timezone.utc).timestamp(),
        }
        responses.append({"status": "success", "fileId": file_id, "filename": filename})
    if stored:
        UPLOADS[session_id] = stored
    return {
        "message": "success" if stored else "error",
        "storage_session_id": session_id,
        "files": responses,
        "succeeded": len(stored),
        "failed": failed,
    }


@app.get("/files/{session_id}")
async def list_session_files(session_id: str) -> list[dict[str, Any]]:
    _prune_uploads()
    files = UPLOADS.get(session_id)
    if not files:
        raise HTTPException(404, "session not found")
    return [
        {
            "fileId": file_id,
            "name": f"{session_id}/{file_id}",
            "filename": stored["name"],
            "lastModified": stored["lastModified"],
        }
        for file_id, stored in files.items()
    ]


@app.get("/sessions/{session_id}/objects/{file_id}")
async def object_info(session_id: str, file_id: str) -> dict[str, str]:
    stored = UPLOADS.get(session_id, {}).get(file_id)
    if not stored:
        raise HTTPException(404, "file not found")
    return {
        "lastModified": stored["lastModified"],
        "originalFilename": stored["name"],
    }


@app.get("/download/{session_id}/{file_id}")
async def download_file(session_id: str, file_id: str) -> Response:
    stored = UPLOADS.get(session_id, {}).get(file_id)
    if not stored:
        raise HTTPException(404, "file not found")
    filename = stored["name"].replace('"', "_")
    return Response(
        content=stored["data"],
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.delete("/files/{session_id}/{file_id}")
async def delete_file(session_id: str, file_id: str) -> dict[str, Any]:
    files = UPLOADS.get(session_id)
    if not files or file_id not in files:
        raise HTTPException(404, "file not found")
    del files[file_id]
    if not files:
        UPLOADS.pop(session_id, None)
    return {"success": True}


TMP_ROOT.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
