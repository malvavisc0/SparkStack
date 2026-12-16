import asyncio
import gc
import logging
import os
import subprocess
import tempfile
from contextlib import asynccontextmanager

import numpy as np
import torch
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from transformers import AutoModelForAudioFrameClassification, AutoProcessor

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MODEL_PATH = os.environ.get("MODEL_PATH", "/models")
DEVICE = os.environ.get(
    "DIARIZATION_DEVICE", "cuda" if torch.cuda.is_available() else "cpu"
)
DEFAULT_THRESHOLD = float(os.environ.get("DIARIZATION_THRESHOLD", "0.5"))
STREAMING_AFTER_SECONDS = float(
    os.environ.get("DIARIZATION_STREAMING_AFTER_SECONDS", "350")
)
SAMPLE_RATE = 16000

processor = None
model = None
diarize_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global processor, model
    logger.info("Loading Nemotron 3 Diarization from %s on %s", MODEL_PATH, DEVICE)

    def load():
        loaded_processor = AutoProcessor.from_pretrained(
            MODEL_PATH, local_files_only=True
        )
        loaded_model = AutoModelForAudioFrameClassification.from_pretrained(
            MODEL_PATH, local_files_only=True
        )
        loaded_model = loaded_model.to(DEVICE)
        loaded_model.eval()
        return loaded_processor, loaded_model

    processor, model = await asyncio.to_thread(load)
    logger.info("Nemotron 3 Diarization ready on %s", DEVICE)
    yield
    logger.info("Shutting down Nemotron 3 Diarization")


app = FastAPI(title="Nemotron 3 Diarization", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health():
    return {
        "status": "healthy" if model is not None else "loading",
        "service": "nemotron-diarizer",
        "model": "nvidia/Nemotron-3-Diarization",
        "device": DEVICE,
        "cuda_available": torch.cuda.is_available(),
        "max_speakers": 8,
        "threshold": DEFAULT_THRESHOLD,
    }


def _decode_audio(path: str) -> np.ndarray:
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "pipe:1",
        ],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(
            result.stderr.decode(errors="replace")[-500:] or "audio decode failed"
        )
    audio = np.frombuffer(result.stdout, dtype=np.float32).copy()
    if audio.size == 0:
        raise ValueError("audio file contained no samples")
    return audio


def _extract_offline(audio: np.ndarray, threshold: float):
    inputs = processor(audio, sampling_rate=SAMPLE_RATE)
    inputs = inputs.to(DEVICE)
    with torch.inference_mode():
        logits = model(**inputs).logits
    return processor.extract_speaker_dict(
        logits, inputs.attention_mask, threshold=threshold
    )[0]


def _extract_streaming(audio: np.ndarray, threshold: float):
    processor.set_streaming_mode("low_latency")

    def chunks():
        yield processor(
            audio[: processor.num_samples_first_audio_chunk],
            sampling_rate=SAMPLE_RATE,
            is_streaming=True,
            is_first_audio_chunk=True,
        )
        mel_frame_idx = processor.num_mel_frames_per_step
        start_idx = processor.audio_chunk_start(mel_frame_idx)
        chunk_samples = processor.num_samples_per_audio_chunk
        while (end_idx := start_idx + chunk_samples) <= audio.shape[0]:
            yield processor(
                audio[start_idx:end_idx],
                sampling_rate=SAMPLE_RATE,
                is_streaming=True,
                is_first_audio_chunk=False,
            )
            mel_frame_idx += processor.num_mel_frames_per_step
            start_idx = processor.audio_chunk_start(mel_frame_idx)
        yield processor(
            audio[start_idx:],
            sampling_rate=SAMPLE_RATE,
            is_streaming=True,
            is_first_audio_chunk=False,
            is_last_audio_chunk=True,
        )

    speaker_cache = None
    logits = []
    with torch.inference_mode():
        for inputs in chunks():
            inputs = inputs.to(DEVICE)
            outputs = model(**inputs, speaker_cache=speaker_cache)
            logits.append(outputs.logits)
            speaker_cache = outputs.speaker_cache
    combined = torch.cat(logits, dim=1)
    return processor.extract_speaker_dict(combined, threshold=threshold)[0]


def _merge_segments(segments, gap: float = 0.15):
    grouped: dict[int, list[tuple[float, float]]] = {}
    for segment in segments:
        start = float(segment["Start"])
        end = float(segment["End"])
        if end <= start:
            continue
        grouped.setdefault(int(segment["Speaker"]), []).append((start, end))
    merged: list[tuple[float, float, int]] = []
    for speaker, intervals in grouped.items():
        intervals.sort()
        current_start, current_end = intervals[0]
        for start, end in intervals[1:]:
            if start <= current_end + gap:
                current_end = max(current_end, end)
            else:
                merged.append((current_start, current_end, speaker))
                current_start, current_end = start, end
        merged.append((current_start, current_end, speaker))
    merged.sort(key=lambda item: (item[0], item[2]))
    return merged


def _apply_speaker_hints(merged, num_speakers, max_speakers):
    if not merged:
        return []
    arrival = []
    for _, _, speaker in merged:
        if speaker not in arrival:
            arrival.append(speaker)
    durations = {
        speaker: sum(end - start for start, end, item in merged if item == speaker)
        for speaker in arrival
    }
    limit = num_speakers if num_speakers is not None else max_speakers
    if limit is not None and limit > 0 and len(arrival) > limit:
        ranked = sorted(
            arrival, key=lambda speaker: durations[speaker], reverse=True
        )[:limit]
        arrival = [speaker for speaker in arrival if speaker in ranked]
    mapping = {speaker: index for index, speaker in enumerate(arrival)}
    return [
        {
            "start": round(start, 2),
            "end": round(end, 2),
            "speaker": mapping[speaker],
        }
        for start, end, speaker in merged
        if speaker in mapping
    ]


@app.post("/diarize")
async def diarize(
    file: UploadFile = File(...),  # noqa: B008
    threshold: float | None = Form(None),
    num_speakers: int | None = Form(None),
    min_speakers: int | None = Form(None),
    max_speakers: int | None = Form(None),
):
    del min_speakers
    if model is None or processor is None:
        raise HTTPException(503, "diarization model is still loading")
    chosen_threshold = DEFAULT_THRESHOLD if threshold is None else threshold
    if not 0.05 <= chosen_threshold <= 0.95:
        raise HTTPException(400, "threshold must be between 0.05 and 0.95")
    suffix = os.path.splitext(file.filename or "")[1] or ".audio"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        async with diarize_lock:
            audio = await asyncio.to_thread(_decode_audio, tmp_path)
            duration = audio.shape[0] / SAMPLE_RATE
            if duration > STREAMING_AFTER_SECONDS:
                raw_segments = await asyncio.to_thread(
                    _extract_streaming, audio, chosen_threshold
                )
            else:
                raw_segments = await asyncio.to_thread(
                    _extract_offline, audio, chosen_threshold
                )
        merged = _merge_segments(raw_segments)
        segments = _apply_speaker_hints(merged, num_speakers, max_speakers)
        return {
            "segments": segments,
            "speaker_count": len({segment["speaker"] for segment in segments}),
            "duration": round(duration, 2),
            "model": "nvidia/Nemotron-3-Diarization",
            "device": DEVICE,
        }
    except HTTPException:
        raise
    except Exception as error:
        logger.error("Diarization failed: %s", error, exc_info=True)
        raise HTTPException(500, f"diarization failed: {error}") from error
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        gc.collect()
        if DEVICE == "cuda":
            torch.cuda.empty_cache()
