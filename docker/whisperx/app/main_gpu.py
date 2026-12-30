"""
WhisperX Batch Processing Service for NVIDIA DGX Spark (Blackwell GPU)
GPU DIARIZATION VERSION - Uses SM_90 spoof for full GPU acceleration

This service provides:
- Perfect transcription (Whisper large-v3-turbo, large-v3 override)
- Word-level timestamps (Wav2Vec2 alignment)
- Speaker diarization (pyannote.audio) - GPU ACCELERATED!

Built from source to support ARM64 + Blackwell (SM_121) architecture.
"""

import asyncio
import gc
import logging
import os
import re
import tempfile
import time
import wave
from contextlib import asynccontextmanager
from typing import NamedTuple

import pandas as pd
import requests
import semver.version
import torch
import torchaudio
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

# Patch 1: PyTorch 2.6+ changed torch.load default to weights_only=True
# Pyannote models were saved with older PyTorch and need weights_only=False
_original_torch_load = torch.load
def _patched_torch_load(*args, **kwargs):
    kwargs['weights_only'] = False
    return _original_torch_load(*args, **kwargs)
torch.load = _patched_torch_load

# Patch 2: NVIDIA's torch version (2.6.0a0+ecf3bae40a) isn't valid semver
# Pyannote.audio tries to parse it and fails. Patch semver to handle this.
_original_semver_parse = semver.version.VersionInfo.parse
@classmethod
def _patched_semver_parse(cls, version):
    # Convert NVIDIA version format to valid semver
    # e.g., "2.6.0a0+ecf3bae40a" -> "2.6.0-alpha.0+ecf3bae40a"
    if isinstance(version, str) and 'a0+' in version:
        version = re.sub(r'(\d+\.\d+\.\d+)a0\+', r'\1-alpha.0+', version)
    elif isinstance(version, str) and 'a0' in version:
        version = re.sub(r'(\d+\.\d+\.\d+)a0', r'\1-alpha.0', version)
    return _original_semver_parse.__func__(cls, version)
semver.version.VersionInfo.parse = _patched_semver_parse

# Patch 3: the torchaudio build in NVIDIA's base image removed some public
# APIs. Keep no-op shims so any code path that still expects them works.

class AudioMetaData(NamedTuple):
    sample_rate: int
    num_frames: int
    num_channels: int

def list_audio_backends():
    return ["ffmpeg", "sox", "sox_io"]

torchaudio.AudioMetaData = AudioMetaData
torchaudio.list_audio_backends = list_audio_backends

import whisperx  # noqa: E402
from whisperx.diarize import DiarizationPipeline  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Global models
whisperx_model = None
align_model = None
diarize_pipeline = None
diarization_disabled = False
device = "cuda" if torch.cuda.is_available() else "cpu"
compute_type = os.getenv(
    "COMPUTE_TYPE",
    "int8_float16" if device == "cuda" else "int8",
)
MODEL_NAME = os.getenv("MODEL_NAME", "large-v3-turbo")
DIARIZATION_BACKEND = os.getenv("DIARIZATION_BACKEND", "nemotron").strip().lower()
NEMOTRON_DIARIZER_URL = os.getenv(
    "NEMOTRON_DIARIZER_URL", "http://nemotron-diarizer:8000"
).rstrip("/")
NEMOTRON_TIMEOUT = float(os.getenv("NEMOTRON_TIMEOUT", "240"))

# The models above are shared globals and CTranslate2/pyannote are not safe
# under concurrent calls, so transcriptions serialize here. /health stays
# lock-free and answers while a request waits.
transcribe_lock = asyncio.Lock()


def _warm_up() -> None:
    """Run one short speech clip so VAD and decode kernels are ready before health."""
    path = os.path.join(os.path.dirname(__file__), "warmup.wav")
    is_temp = not os.path.exists(path)
    try:
        if is_temp:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                path = tmp.name
            with wave.open(path, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"\x00\x00" * 16000)
        started = time.monotonic()
        whisperx_model.transcribe(path, batch_size=16, language="en")
        logger.info("🔥 Whisper warm-up complete in %.1fs", time.monotonic() - started)
    except Exception as error:
        logger.warning("Whisper warm-up failed (first request may be slower): %s", error)
    finally:
        if is_temp and path and os.path.exists(path):
            os.remove(path)
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load and warm models on startup"""
    global whisperx_model

    logger.info("🚀 Loading WhisperX models (GPU DIARIZATION ENABLED)...")
    logger.info(f"   Device: {device}")
    logger.info(f"   Compute type: {compute_type}")
    logger.info(f"   CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        logger.info(f"   GPU: {torch.cuda.get_device_name(0)}")
        # Log the spoofed capability
        cap = torch.cuda.get_device_capability(0)
        logger.info(f"   Compute Capability (reported): SM_{cap[0]}{cap[1]}")

    # Load Whisper model
    logger.info(f"📦 Loading Whisper {MODEL_NAME}...")
    whisperx_model = whisperx.load_model(
        MODEL_NAME,
        device=device,
        compute_type=compute_type
    )

    logger.info("🔥 Warming up Whisper %s...", MODEL_NAME)
    await asyncio.to_thread(_warm_up)

    logger.info("✅ WhisperX ready for GPU-accelerated batch processing!")

    yield

    logger.info("👋 Shutting down WhisperX service...")


app = FastAPI(
    title="WhisperX Batch Processing Service (GPU)",
    description=(
        "Perfect transcription with GPU-accelerated speaker diarization. "
        "Built for NVIDIA DGX Spark (Blackwell)."
    ),
    version="1.1.0-gpu",
    lifespan=lifespan
)


@app.get("/health")
async def health():
    """Health check"""
    cap = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else (0, 0)
    return {
        "status": "healthy" if whisperx_model else "loading",
        "service": "whisperx-batch-gpu",
        "device": device,
        "compute_type": compute_type,
        "diarization_device": os.getenv("DIARIZATION_DEVICE", device),
        "diarization_backend": DIARIZATION_BACKEND,
        "diarization_model": (
            "nvidia/Nemotron-3-Diarization"
            if DIARIZATION_BACKEND == "nemotron"
            else os.getenv("DIARIZATION_MODEL", "pyannote/speaker-diarization-3.1")
        ),
        "model": f"whisper-{MODEL_NAME}",
        "cuda_available": torch.cuda.is_available(),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "compute_capability": f"SM_{cap[0]}{cap[1]}",
    }


def _speaker_dataframe(segments: list[dict]) -> pd.DataFrame:
    rows = []
    for segment in segments:
        speaker = segment.get("speaker", 0)
        label = f"SPEAKER_{speaker:02d}" if isinstance(speaker, int) else str(speaker)
        rows.append(
            (float(segment["start"]), float(segment["end"]), label)
        )
    if not rows:
        return pd.DataFrame(columns=["start", "end", "speaker"])
    return pd.DataFrame(rows, columns=["start", "end", "speaker"]).sort_values("start")


def _nemotron_diarize(
    path: str,
    num_speakers: int | None,
    min_speakers: int | None,
    max_speakers: int | None,
) -> pd.DataFrame:
    fields = {}
    if num_speakers is not None:
        fields["num_speakers"] = str(num_speakers)
    if min_speakers is not None:
        fields["min_speakers"] = str(min_speakers)
    if max_speakers is not None:
        fields["max_speakers"] = str(max_speakers)
    with open(path, "rb") as audio_file:
        response = requests.post(
            NEMOTRON_DIARIZER_URL + "/diarize",
            files={
                "file": (
                    os.path.basename(path),
                    audio_file,
                    "application/octet-stream",
                )
            },
            data=fields,
            timeout=NEMOTRON_TIMEOUT,
        )
    if response.status_code != 200:
        raise RuntimeError(
            f"Nemotron diarizer HTTP {response.status_code}: {response.text[:300]}"
        )
    payload = response.json()
    return _speaker_dataframe(payload.get("segments", []))


def _pyannote_diarize(
    path: str,
    diarize_device: str,
    num_speakers: int | None,
    min_speakers: int | None,
    max_speakers: int | None,
) -> pd.DataFrame:
    global diarize_pipeline
    if diarize_pipeline is None:
        diarization_model = os.getenv(
            "DIARIZATION_MODEL", "pyannote/speaker-diarization-3.1"
        )
        if diarization_model.endswith(("3.1", "3.0")):
            import pyannote.audio.pipelines.speaker_diarization as _sd

            _sd.get_plda = lambda *args, **kwargs: None
        diarize_pipeline = DiarizationPipeline(
            model_name=diarization_model,
            token=os.getenv("HF_TOKEN"),
            device=diarize_device,
        )
    return diarize_pipeline(
        path,
        num_speakers=num_speakers,
        min_speakers=min_speakers,
        max_speakers=max_speakers,
    )


@app.post("/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),  # noqa: B008
    language: str = Form("auto"),
    num_speakers: int | None = Form(None),
    min_speakers: int | None = Form(None),
    max_speakers: int | None = Form(None)
):
    """
    Transcribe audio file with GPU-accelerated speaker diarization.

    Args:
        file: Audio file (WAV, MP3, M4A, etc.)
        language: Language code or "auto" for detection
        num_speakers: Exact number of speakers (if known)
        min_speakers: Minimum speakers (if uncertain)
        max_speakers: Maximum speakers (if uncertain)

    Returns:
        Transcript with speaker labels and word-level timestamps
    """
    logger.info(f"📥 Received file: {file.filename}")

    # Save uploaded file
    suffix = os.path.splitext(file.filename or "")[1]
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        content = await file.read()
        tmp.write(content)
        tmp_path = tmp.name

    try:
        async with transcribe_lock:
            # Step 1: Transcribe with WhisperX (in a worker thread so /health
            # keeps answering while GPU work runs)
            logger.info("🎤 Step 1: Transcribing audio...")
            result = await asyncio.to_thread(
                whisperx_model.transcribe,
                tmp_path,
                batch_size=16,
                language=None if language == "auto" else language
            )

            language_detected = result["language"]
            logger.info(f"   Detected language: {language_detected}")

            # Step 2: Align (word-level timestamps)
            logger.info("⏱️  Step 2: Aligning word timestamps...")
            global align_model
            if align_model is None or align_model[1]["language"] != language_detected:
                align_model = await asyncio.to_thread(
                    whisperx.load_align_model,
                    language_code=language_detected,
                    device=device
                )

            result = await asyncio.to_thread(
                whisperx.align,
                result["segments"],
                align_model[0],
                align_model[1],
                tmp_path,
                device,
                return_char_alignments=False
            )

            # Step 3: Diarization (speaker identification) - GPU ACCELERATED!
            diarize_device = os.getenv("DIARIZATION_DEVICE", device)
            speakers = {}
            diarization_status = "unavailable"
            diarization_backend = "unavailable"
            global diarize_pipeline, diarization_disabled
            if not diarization_disabled:
                try:
                    logger.info(
                        "Step 3: identifying speakers (backend=%s, device=%s)",
                        DIARIZATION_BACKEND,
                        diarize_device,
                    )
                    diarize_segments = None
                    if DIARIZATION_BACKEND == "nemotron":
                        try:
                            diarize_segments = await asyncio.to_thread(
                                _nemotron_diarize,
                                tmp_path,
                                num_speakers,
                                min_speakers,
                                max_speakers,
                            )
                            diarization_backend = "nemotron"
                        except Exception as nemotron_error:
                            logger.warning(
                                "Nemotron diarization failed (%s); "
                                "falling back to pyannote",
                                nemotron_error,
                            )
                    if diarize_segments is None:
                        diarize_segments = await asyncio.to_thread(
                            _pyannote_diarize,
                            tmp_path,
                            diarize_device,
                            num_speakers,
                            min_speakers,
                            max_speakers,
                        )
                        diarization_backend = "pyannote"

                    # Step 4: Assign speakers to words
                    logger.info("🔗 Step 4: Assigning speakers to words...")
                    result = whisperx.assign_word_speakers(diarize_segments, result)

                    for segment in result["segments"]:
                        speaker = segment.get("speaker", "UNKNOWN")
                        if speaker not in speakers:
                            speakers[speaker] = {"duration": 0, "segments": 0}
                        speakers[speaker]["duration"] += segment["end"] - segment["start"]
                        speakers[speaker]["segments"] += 1
                    diarization_status = diarize_device
                except Exception as diarization_error:
                    diarization_disabled = True
                    diarize_pipeline = None
                    logger.warning(
                        "Diarization unavailable: %s. Returning transcription without "
                        "speaker labels. Fix the diarization backend and restart the "
                        "service to re-enable diarization.",
                        diarization_error,
                    )

            # Format response
            logger.info("✅ Processing complete!")

            return {
                "status": "success",
                "language": language_detected,
                "segments": result["segments"],
                "word_segments": result.get("word_segments", []),
                "speakers": speakers,
                "num_speakers": len(speakers),
                "diarization_device": diarization_status,
                "diarization_backend": diarization_backend,
            }

    except Exception as e:
        logger.error(f"❌ Processing error: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="transcription failed — see service logs"
        ) from e

    finally:
        # Cleanup — outside the lock: none of this touches the shared models,
        # so queued requests should not wait for gc + cache release.
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

        # Free GPU memory
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()


@app.get("/")
async def root():
    """API info"""
    return {
        "service": "WhisperX Batch Processing (GPU)",
        "version": "1.1.0-gpu",
        "platform": "NVIDIA DGX Spark (Blackwell)",
        "endpoint": "POST /transcribe",
        "features": [
            "Fast transcription (Whisper large-v3-turbo, large-v3 override)",
            "Word-level timestamps (Wav2Vec2 alignment)",
            "Speaker diarization (Nemotron 3 Diarization sidecar, 8 speakers)",
            "Full GPU acceleration (Blackwell SM_121 → SM_90 spoof)"
        ]
    }


def _openai_stt_language(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip().lower()
    if raw in ("", "auto"):
        return None
    names = {
        "english": "en",
        "german": "de",
        "deutsch": "de",
        "spanish": "es",
        "espanol": "es",
        "español": "es",
        "french": "fr",
        "italian": "it",
        "portuguese": "pt",
        "dutch": "nl",
    }
    for word, code in names.items():
        if raw.startswith(word):
            return code
    if len(raw) >= 2 and raw[:2].isalpha():
        return raw[:2]
    return None


@app.post("/v1/audio/transcriptions")
async def openai_transcriptions(
    file: UploadFile = File(...),  # noqa: B008
    model: str | None = Form(None),
    language: str | None = Form("auto"),
    response_format: str | None = Form("json"),
    prompt: str | None = Form(None),
    temperature: float | None = Form(None),
):
    """OpenAI-compatible transcription endpoint for LibreChat and other apps."""
    del model, response_format, prompt, temperature
    suffix = os.path.splitext(file.filename or "")[1]
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        async with transcribe_lock:
            result = await asyncio.to_thread(
                whisperx_model.transcribe,
                tmp_path,
                batch_size=16,
                language=_openai_stt_language(language),
            )
            text = " ".join(
                str(segment.get("text", "")).strip()
                for segment in result.get("segments", [])
            ).strip()
            return {"text": text}
    except Exception as error:
        logger.error("❌ OpenAI STT error: %s", error, exc_info=True)
        raise HTTPException(
            status_code=500, detail="transcription failed — see service logs"
        ) from error
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()
