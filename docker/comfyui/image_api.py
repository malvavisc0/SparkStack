#!/usr/bin/env python3
"""SparkStack image API for ComfyUI FLUX.3 Klein (NVFP4 by default)."""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import logging
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

import httpx
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from PIL import Image, ImageOps

log = logging.getLogger("image_api")

COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
COMFY_PORT = int(os.environ.get("COMFY_PORT", "8188"))
COMFY_MAIN = os.environ.get("COMFY_MAIN", "/opt/ComfyUI/main.py")
COMFY_EXTRA_CONFIG = os.environ.get(
    "COMFY_EXTRA_CONFIG", "/config/extra_model_paths.yaml"
)
COMFY_TEMPLATE = os.environ.get("COMFY_TEMPLATE", "/config/workflows/t2i.json")
COMFY_SPAWN = os.environ.get("COMFY_SPAWN", "1") != "0"
COMFY_INPUT_DIR = Path(os.environ.get("COMFY_INPUT_DIR", "/tmp/comfy-input"))
COMFY_OUTPUT_DIR = Path(os.environ.get("COMFY_OUTPUT_DIR", "/tmp/comfy-output"))
COMFY_TEMP_DIR = Path(os.environ.get("COMFY_TEMP_DIR", "/tmp/comfy-temp"))
COMFY_EXTRA_ARGS = shlex.split(os.environ.get("COMFY_EXTRA_ARGS", ""))

DEFAULT_MODEL_FILE = os.environ.get(
    "FLUX3_MODEL_FILE", "flux3-image-klein-nvfp4.safetensors"
)
DEFAULT_QUALITY = os.environ.get("FLUX3_DEFAULT_QUALITY") or (
    "bf16" if "bf16" in DEFAULT_MODEL_FILE else "nvfp4"
)
QUALITY_MODELS = {
    "nvfp4": "flux3-image-klein-nvfp4.safetensors",
    "bf16": "flux3-image-klein-bf16.safetensors",
}
QUALITY_ALIASES = {
    "nvfp4": "nvfp4",
    "fast": "nvfp4",
    "low": "nvfp4",
    "medium": "nvfp4",
    "standard": "nvfp4",
    "bf16": "bf16",
    "high": "bf16",
    "hd": "bf16",
    "xhigh": "bf16",
    "max": "bf16",
}
TEXT_ENCODER = os.environ.get("FLUX3_TEXT_ENCODER", "qwen3vl_4b_bf16.safetensors")
VAE_FILE = os.environ.get("FLUX3_VAE", "flux2-vae.safetensors")
SEEDVR2_UNET = os.environ.get("FLUX3_SEEDVR2_UNET", "seedvr2_3b_nvfp4.safetensors")
SEEDVR2_VAE = os.environ.get("FLUX3_SEEDVR2_VAE", "seedvr2_ema_vae_fp16.safetensors")
SEEDVR2_COLOR = os.environ.get("FLUX3_SEEDVR2_COLOR", "lab")
DEFAULT_STEPS = int(os.environ.get("FLUX3_DEFAULT_STEPS", "16"))
DEFAULT_SAMPLER = os.environ.get("FLUX3_DEFAULT_SAMPLER", "euler")
DEFAULT_SCHEDULER = os.environ.get("FLUX3_DEFAULT_SCHEDULER", "simple")
DEFAULT_ALPHA = float(os.environ.get("FLUX3_ALPHA", "6.93"))
DEFAULT_UPSCALER = os.environ.get("FLUX3_DEFAULT_UPSCALER", "RealESRGAN_x4.pth")
MAX_IMAGES = int(os.environ.get("FLUX3_MAX_IMAGES", "10"))
MAX_BATCH = int(os.environ.get("FLUX3_MAX_BATCH", "4"))
MAX_DIMENSION = int(os.environ.get("FLUX3_MAX_DIMENSION", "4096"))
MAX_HIRES_DIMENSION = int(os.environ.get("FLUX3_MAX_HIRES_DIMENSION", "8192"))
JOB_TIMEOUT = float(os.environ.get("FLUX3_JOB_TIMEOUT", "600"))

UPSCALER_ALIASES = {
    "real-esrgan": "RealESRGAN_x4.pth",
    "real-esrgan-x4": "RealESRGAN_x4.pth",
    "realesrgan": "RealESRGAN_x4.pth",
    "realesrgan_x4": "RealESRGAN_x4.pth",
    "realesrgan-x4": "RealESRGAN_x4.pth",
    "real_esrgan_x4": "RealESRGAN_x4.pth",
    "4x-ultrasharp": "4x-UltraSharp.pth",
    "4x-ultrasharp.pth": "4x-UltraSharp.pth",
    "4x_ultrasharp": "4x-UltraSharp.pth",
    "ultrasharp": "4x-UltraSharp.pth",
}

SAMPLER_ALIASES = {
    "dpm++2m": "dpmpp_2m",
    "dpm++2m_sde": "dpmpp_2m_sde",
    "dpm++2s_a": "dpmpp_2s_ancestral",
    "dpm++3m_sde": "dpmpp_3m_sde",
    "dpm++sde": "dpmpp_sde",
    "dpm++2m_karras": "dpmpp_2m",
}
SCHEDULER_ALIASES = {
    "normal": "normal",
    "karras": "karras",
    "exponential": "exponential",
    "sgm_uniform": "sgm_uniform",
    "ddim_uniform": "ddim_uniform",
    "simple": "simple",
    "beta": "beta",
    "linear_quadratic": "linear_quadratic",
    "kl_optimal": "kl_optimal",
}
EXTRA_RE = re.compile(
    r"<sd_cpp_extra_args>\s*(\{.*?\})\s*</sd_cpp_extra_args>",
    re.DOTALL,
)
SIZE_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")

EXECUTOR = ThreadPoolExecutor(max_workers=1)
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
COMFY_PROC: subprocess.Popen[bytes] | None = None
TEMPLATE_CACHE: dict[str, Any] | None = None


class ImageRequestError(ValueError):
    """Invalid client input."""


def align_dimension(value: Any, lower: int = 256, upper: int = MAX_DIMENSION) -> int:
    try:
        number = round(float(value))
    except (TypeError, ValueError) as error:
        raise ImageRequestError(f"invalid dimension: {value!r}") from error
    number = max(lower, min(upper, number))
    number = int(round(number / 16.0) * 16)
    return max(lower, number)


def parse_size(value: str | None) -> tuple[int, int]:
    if value is None or str(value).strip().lower() in ("", "auto"):
        return 1024, 1024
    match = SIZE_RE.match(str(value))
    if not match:
        raise ImageRequestError("size must be WIDTHxHEIGHT, for example 1024x1024")
    return align_dimension(match.group(1)), align_dimension(match.group(2))


def parse_steps(value: Any) -> int:
    if value is None or value == "":
        return DEFAULT_STEPS
    try:
        steps = int(value)
    except (TypeError, ValueError) as error:
        raise ImageRequestError(f"invalid steps: {value!r}") from error
    if not 1 <= steps <= 100:
        raise ImageRequestError("steps must be between 1 and 100")
    return steps


def parse_sampler(value: Any) -> str:
    if not value:
        return DEFAULT_SAMPLER
    name = str(value).strip()
    return SAMPLER_ALIASES.get(name.lower(), name)


def parse_scheduler(value: Any) -> str:
    if not value:
        return DEFAULT_SCHEDULER
    name = str(value).strip()
    lowered = name.lower()
    return SCHEDULER_ALIASES.get(lowered, lowered)


def parse_seed(value: Any) -> int:
    if value is None or value == "":
        return secrets.randbits(63)
    try:
        seed = int(value)
    except (TypeError, ValueError) as error:
        raise ImageRequestError(f"invalid seed: {value!r}") from error
    return seed % (1 << 64)


def parse_extra_args(prompt: str) -> tuple[str, dict[str, Any]]:
    match = EXTRA_RE.search(prompt)
    if not match:
        return prompt.strip(), {}
    try:
        extra = json.loads(match.group(1))
    except json.JSONDecodeError as error:
        raise ImageRequestError(f"invalid <sd_cpp_extra_args> JSON: {error}") from error
    if not isinstance(extra, dict):
        raise ImageRequestError("<sd_cpp_extra_args> must contain a JSON object")
    cleaned = EXTRA_RE.sub("", prompt).strip()
    return cleaned, extra


def decode_base64_image(value: Any) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ImageRequestError("image data must be a non-empty base64 string")
    payload = (
        value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    )
    try:
        data = base64.b64decode(payload, validate=True)
    except Exception as error:
        raise ImageRequestError("invalid base64 image data") from error
    if not data:
        raise ImageRequestError("empty image data")
    return data


def parse_quality(value: Any) -> str:
    if not value:
        return DEFAULT_QUALITY
    name = str(value).strip().lower()
    if name == "auto":
        return DEFAULT_QUALITY
    if name in QUALITY_ALIASES:
        return QUALITY_ALIASES[name]
    raise ImageRequestError(
        "quality must be nvfp4 or bf16 (or an OpenAI alias such as auto/low/medium/high)"
    )


def parse_batch_size(value: Any) -> int:
    if value is None or value == "":
        return 1
    try:
        size = int(value)
    except (TypeError, ValueError) as error:
        raise ImageRequestError(f"invalid batch size: {value!r}") from error
    if not 1 <= size <= MAX_BATCH:
        raise ImageRequestError(f"batch size must be between 1 and {MAX_BATCH}")
    return size


def parse_upscaler(value: Any) -> str:
    raw = str(value or DEFAULT_UPSCALER).strip()
    key = raw.lower()
    if key.startswith("seedvr2") or key.startswith("seedvr"):
        return "SeedVR2"
    if key in UPSCALER_ALIASES:
        return UPSCALER_ALIASES[key]
    if not Path(raw).suffix:
        return raw + ".pth"
    return raw


def parse_hires(value: Any) -> dict[str, Any] | None:
    if not value:
        return None
    if not isinstance(value, dict):
        raise ImageRequestError("hires must be an object")
    if not value.get("enabled"):
        return None
    try:
        scale = float(value.get("scale", 1.5))
    except (TypeError, ValueError) as error:
        raise ImageRequestError(f"invalid hires scale: {value.get('scale')!r}") from error
    if not 1.0 <= scale <= 4.0:
        raise ImageRequestError("hires scale must be between 1.0 and 4.0")
    return {"scale": scale, "upscaler": parse_upscaler(value.get("upscaler"))}


def _options_from_extra(
    extra: dict[str, Any],
    payload: dict[str, Any] | None = None,
    sample_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sample_params = sample_params or {}
    payload = payload or {}
    extra_samples = extra.get("sample_params") or {}
    if not isinstance(extra_samples, dict):
        raise ImageRequestError("sample_params must be an object")
    if not isinstance(sample_params, dict):
        raise ImageRequestError("sample_params must be an object")
    steps_raw = (
        sample_params.get("sample_steps")
        or extra_samples.get("sample_steps")
        or payload.get("steps")
    )
    sampler_raw = (
        sample_params.get("sample_method")
        or extra_samples.get("sample_method")
        or payload.get("sampler")
    )
    scheduler_raw = (
        sample_params.get("scheduler")
        or extra_samples.get("scheduler")
        or payload.get("scheduler")
    )
    seed_raw = payload.get("seed")
    if seed_raw is None:
        seed_raw = extra.get("seed")
    hires = payload.get("hires")
    if hires is None:
        hires = extra.get("hires")
    quality = payload.get("quality")
    if quality is None:
        quality = extra.get("quality")
    batch_raw = payload.get("n")
    if batch_raw is None:
        batch_raw = payload.get("batch_size")
    if batch_raw is None:
        batch_raw = extra.get("n", extra.get("batch_size"))
    return {
        "steps": parse_steps(steps_raw),
        "sampler": parse_sampler(sampler_raw),
        "scheduler": parse_scheduler(scheduler_raw),
        "seed": parse_seed(seed_raw),
        "hires": parse_hires(hires),
        "quality": parse_quality(quality),
        "batch_size": parse_batch_size(batch_raw),
    }


def _load_template() -> dict[str, Any]:
    global TEMPLATE_CACHE
    if TEMPLATE_CACHE is None:
        try:
            TEMPLATE_CACHE = json.loads(Path(COMFY_TEMPLATE).read_text())
        except OSError as error:
            raise RuntimeError(
                f"cannot read FLUX.3 template {COMFY_TEMPLATE}: {error}"
            ) from error
    return copy.deepcopy(TEMPLATE_CACHE)


def build_t2i_graph(
    prompt: str,
    width: int,
    height: int,
    seed: int,
    steps: int,
    sampler: str,
    scheduler: str,
    prefix: str,
    unet_name: str = DEFAULT_MODEL_FILE,
    batch_size: int = 1,
) -> dict[str, Any]:
    graph = _load_template()
    graph["28"]["inputs"]["value"] = prompt
    graph["9"]["inputs"]["filename_prefix"] = prefix
    graph["128:101"]["inputs"]["unet_name"] = unet_name
    graph["128:102"]["inputs"]["clip_name"] = TEXT_ENCODER
    graph["128:103"]["inputs"]["vae_name"] = VAE_FILE
    graph["128:130"]["inputs"]["value"] = DEFAULT_ALPHA
    graph["25"]["inputs"]["width"] = width
    graph["25"]["inputs"]["height"] = height
    graph["128:106"]["inputs"]["width"] = width
    graph["128:106"]["inputs"]["height"] = height
    graph["128:106"]["inputs"]["batch_size"] = batch_size
    graph["128:132"]["inputs"]["width"] = width
    graph["128:132"]["inputs"]["height"] = height
    graph["128:107"]["inputs"]["seed"] = seed
    graph["128:107"]["inputs"]["steps"] = steps
    graph["128:107"]["inputs"]["sampler_name"] = sampler
    graph["128:107"]["inputs"]["scheduler"] = scheduler
    graph.pop("19", None)
    return graph


def build_edit_graph(
    prompt: str,
    width: int,
    height: int,
    seed: int,
    steps: int,
    sampler: str,
    scheduler: str,
    image_names: list[str],
    prefix: str,
    unet_name: str = DEFAULT_MODEL_FILE,
    batch_size: int = 1,
) -> dict[str, Any]:
    graph: dict[str, Any] = {
        "128:101": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet_name, "weight_dtype": "default"},
        },
        "128:102": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": TEXT_ENCODER,
                "type": "flux3",
                "device": "default",
            },
        },
        "128:103": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": VAE_FILE},
        },
        "128:104": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["128:102", 0], "text": prompt},
        },
        "128:105": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["128:102", 0], "text": ""},
        },
        "128:130": {"class_type": "PrimitiveFloat", "inputs": {"value": DEFAULT_ALPHA}},
        "128:131": {
            "class_type": "ComfyMathExpression",
            "inputs": {"expression": "log(a)", "values.a": ["128:130", 0]},
        },
        "128:132": {
            "class_type": "ModelSamplingFlux",
            "inputs": {
                "max_shift": ["128:131", 0],
                "base_shift": ["128:131", 0],
                "width": width,
                "height": height,
                "model": ["128:101", 0],
            },
        },
        "128:139": {
            "class_type": "EmptyFlux2LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "128:137": {
            "class_type": "RepeatLatentBatch",
            "inputs": {"samples": ["128:139", 0], "amount": batch_size},
        },
    }
    ref_inputs: dict[str, Any] = {
        "positive": ["128:104", 0],
        "negative": ["128:105", 0],
        "vae": ["128:103", 0],
        "resolution": "resize",
        "resolution.megapixels": 1.0,
    }
    for index, name in enumerate(image_names):
        node_id = f"load_{index}"
        graph[node_id] = {
            "class_type": "LoadImage",
            "inputs": {"image": name},
        }
        ref_inputs[f"images.image{index}"] = [node_id, 0]
    graph["128:136"] = {"class_type": "ReferenceMultiLatent", "inputs": ref_inputs}
    graph["128:107"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": seed,
            "steps": steps,
            "cfg": 1.0,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "denoise": 1.0,
            "model": ["128:132", 0],
            "positive": ["128:136", 0],
            "negative": ["128:136", 1],
            "latent_image": ["128:137", 0],
        },
    }
    graph["128:108"] = {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["128:107", 0], "vae": ["128:103", 0]},
    }
    graph["9"] = {
        "class_type": "SaveImage",
        "inputs": {"images": ["128:108", 0], "filename_prefix": prefix},
    }
    return graph


def build_upscale_graph(
    image_name: str,
    upscaler: str,
    width: int,
    height: int,
    prefix: str,
) -> dict[str, Any]:
    return {
        "load": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "loader": {
            "class_type": "UpscaleModelLoader",
            "inputs": {"model_name": upscaler},
        },
        "upscale": {
            "class_type": "ImageUpscaleWithModel",
            "inputs": {"upscale_model": ["loader", 0], "image": ["load", 0]},
        },
        "scale": {
            "class_type": "ImageScale",
            "inputs": {
                "image": ["upscale", 0],
                "upscale_method": "lanczos",
                "width": width,
                "height": height,
                "crop": "center",
            },
        },
        "save": {
            "class_type": "SaveImage",
            "inputs": {"images": ["scale", 0], "filename_prefix": prefix},
        },
    }


def build_seedvr2_graph(
    image_name: str,
    width: int,
    height: int,
    seed: int,
    prefix: str,
) -> dict[str, Any]:
    return {
        "load": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "resize": {
            "class_type": "ResizeImageMaskNode",
            "inputs": {
                "input": ["load", 0],
                "resize_type": "scale dimensions",
                "resize_type.width": width,
                "resize_type.height": height,
                "resize_type.crop": "disabled",
                "scale_method": "lanczos",
            },
        },
        "pre": {
            "class_type": "SeedVR2Preprocess",
            "inputs": {"resized_images": ["resize", 0]},
        },
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": SEEDVR2_VAE}},
        "unet": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": SEEDVR2_UNET, "weight_dtype": "default"},
        },
        "encode": {
            "class_type": "VAEEncodeTiled",
            "inputs": {
                "pixels": ["pre", 0],
                "vae": ["vae", 0],
                "tile_size": 512,
                "overlap": 128,
                "temporal_size": 4096,
                "temporal_overlap": 8,
            },
        },
        "cond": {
            "class_type": "SeedVR2Conditioning",
            "inputs": {"model": ["unet", 0], "vae_conditioning": ["encode", 0]},
        },
        "ks": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": 1,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
                "model": ["unet", 0],
                "positive": ["cond", 0],
                "negative": ["cond", 1],
                "latent_image": ["encode", 0],
            },
        },
        "decode": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["ks", 0],
                "vae": ["vae", 0],
                "tile_size": 512,
                "overlap": 128,
                "temporal_size": 4096,
                "temporal_overlap": 8,
            },
        },
        "post": {
            "class_type": "SeedVR2PostProcessing",
            "inputs": {
                "images": ["decode", 0],
                "original_resized_images": ["resize", 0],
                "color_correction_method": SEEDVR2_COLOR,
            },
        },
        "save": {
            "class_type": "SaveImage",
            "inputs": {"images": ["post", 0], "filename_prefix": prefix},
        },
    }


def _format_comfy_error(status: dict[str, Any]) -> str:
    for message in status.get("messages", []) or []:
        if isinstance(message, list) and len(message) == 2:
            kind, detail = message
            if kind in ("execution_error", "execution_interrupted") and isinstance(
                detail, dict
            ):
                return str(
                    detail.get("exception_message")
                    or detail.get("exception_type")
                    or json.dumps(detail)[:1000]
                )
    return json.dumps(status)[:1000]


def _remove_output_file(info: dict[str, Any]) -> None:
    if info.get("type", "output") != "output":
        return
    path = (
        COMFY_OUTPUT_DIR / str(info.get("subfolder", "")) / str(info.get("filename", ""))
    )
    with suppress(OSError):
        path.unlink()


def _comfy_execute(graph: dict[str, Any], timeout: float) -> list[bytes]:
    with httpx.Client(base_url=COMFY_URL, timeout=60.0) as client:
        response = client.post(
            "/prompt",
            json={"prompt": graph, "client_id": "sparkstack-image-api"},
        )
        if response.status_code != 200:
            raise RuntimeError(f"ComfyUI rejected the workflow: {response.text[:1200]}")
        data = response.json()
        if data.get("node_errors"):
            raise RuntimeError(
                f"ComfyUI workflow errors: {json.dumps(data['node_errors'])[:1200]}"
            )
        prompt_id = data.get("prompt_id")
        if not prompt_id:
            raise RuntimeError("ComfyUI returned no prompt id")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            history = client.get(f"/history/{prompt_id}")
            if history.status_code == 200:
                entry = history.json().get(prompt_id)
                if entry:
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        raise RuntimeError(_format_comfy_error(status))
                    images: list[bytes] = []
                    for node_output in (entry.get("outputs") or {}).values():
                        for image in node_output.get("images", []) or []:
                            view = client.get(
                                "/view",
                                params={
                                    "filename": image["filename"],
                                    "subfolder": image.get("subfolder", ""),
                                    "type": image.get("type", "output"),
                                },
                            )
                            view.raise_for_status()
                            images.append(view.content)
                            _remove_output_file(image)
                    if images:
                        return images
                    if status.get("completed"):
                        raise RuntimeError("ComfyUI completed without an image")
            time.sleep(0.25)
    raise TimeoutError(f"image generation exceeded {timeout:.0f}s")


def _write_input_image(
    data: bytes, prefix: str, tmp_files: list[str]
) -> tuple[str, int, int]:
    try:
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            width, height = image.size
            if max(width, height) > MAX_HIRES_DIMENSION:
                image.thumbnail(
                    (MAX_HIRES_DIMENSION, MAX_HIRES_DIMENSION), Image.Resampling.LANCZOS
                )
                width, height = image.size
            name = f"{prefix}_{uuid.uuid4().hex[:10]}.png"
            path = COMFY_INPUT_DIR / name
            image.save(path, format="PNG")
            tmp_files.append(name)
            return name, width, height
    except Exception as error:
        raise ImageRequestError(f"invalid image input: {error}") from error


def _write_input_png(data: bytes, prefix: str, tmp_files: list[str]) -> str:
    name = f"{prefix}_{uuid.uuid4().hex[:10]}.png"
    path = COMFY_INPUT_DIR / name
    path.write_bytes(data)
    tmp_files.append(name)
    return name


def _run_job(params: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    tmp_files: list[str] = []
    try:
        width = params.get("width")
        height = params.get("height")
        images_data: list[bytes] = params.get("images") or []
        if (width is None or height is None) and images_data:
            with Image.open(io.BytesIO(images_data[0])) as image:
                source_w, source_h = image.size
            width = width if width is not None else align_dimension(source_w)
            height = height if height is not None else align_dimension(source_h)
        width = align_dimension(width if width is not None else 1024)
        height = align_dimension(height if height is not None else 1024)
        prompt = params["prompt"]
        seed = params["seed"]
        steps = params["steps"]
        sampler = params["sampler"]
        scheduler = params["scheduler"]
        quality = params["quality"]
        batch_size = params["batch_size"]
        unet_name = QUALITY_MODELS[quality]
        prefix = f"sparkstack/{params.get('kind', 'image')}_{uuid.uuid4().hex[:10]}"
        if images_data:
            image_names = []
            for index, data in enumerate(images_data):
                name, _, _ = _write_input_image(data, f"edit_{index}", tmp_files)
                image_names.append(name)
            graph = build_edit_graph(
                prompt,
                width,
                height,
                seed,
                steps,
                sampler,
                scheduler,
                image_names,
                prefix,
                unet_name,
                batch_size,
            )
        else:
            graph = build_t2i_graph(
                prompt,
                width,
                height,
                seed,
                steps,
                sampler,
                scheduler,
                prefix,
                unet_name,
                batch_size,
            )
        images = _comfy_execute(graph, JOB_TIMEOUT)
        final_width, final_height = width, height
        upscaler = None
        hires = params.get("hires")
        if hires:
            upscaler = hires["upscaler"]
            target_width = align_dimension(
                round(width * hires["scale"]), lower=256, upper=MAX_HIRES_DIMENSION
            )
            target_height = align_dimension(
                round(height * hires["scale"]), lower=256, upper=MAX_HIRES_DIMENSION
            )
            upscaled_images: list[bytes] = []
            for index, image in enumerate(images):
                image_name = _write_input_png(image, f"hires_base_{index}", tmp_files)
                if upscaler == "SeedVR2":
                    hires_graph = build_seedvr2_graph(
                        image_name,
                        target_width,
                        target_height,
                        seed,
                        f"{prefix}_hires_{index}",
                    )
                else:
                    hires_graph = build_upscale_graph(
                        image_name,
                        upscaler,
                        target_width,
                        target_height,
                        f"{prefix}_hires_{index}",
                    )
                upscaled = _comfy_execute(hires_graph, JOB_TIMEOUT)
                upscaled_images.append(upscaled[0])
            images = upscaled_images
            final_width, final_height = target_width, target_height
        return {
            "images": images,
            "width": final_width,
            "height": final_height,
            "quality": quality,
            "seed": seed,
            "steps": steps,
            "sampler": sampler,
            "scheduler": scheduler,
            "upscaler": upscaler,
            "elapsed_s": round(time.monotonic() - started, 2),
        }
    finally:
        for name in tmp_files:
            with suppress(OSError):
                (COMFY_INPUT_DIR / name).unlink()


def run_job_sync(params: dict[str, Any]) -> dict[str, Any]:
    future = EXECUTOR.submit(_run_job, params)
    result = future.result(timeout=JOB_TIMEOUT * 2 + 60)
    images = result.pop("images")
    result["images"] = [
        {"b64_json": base64.b64encode(image).decode("ascii")} for image in images
    ]
    return result


def submit_job(params: dict[str, Any]) -> dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:8]}_{secrets.randbits(32):08x}"
    state: dict[str, Any] = {
        "id": job_id,
        "status": "queued",
        "poll_url": f"/sdcpp/v1/job?id={job_id}",
        "result": None,
        "error": None,
    }
    with JOBS_LOCK:
        JOBS[job_id] = state
        if len(JOBS) > 200:
            for old_id in list(JOBS)[: len(JOBS) - 200]:
                JOBS.pop(old_id, None)

    def worker() -> None:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "running"
        try:
            result = _run_job(params)
            images = result.pop("images")
            result_data = {
                "images": [
                    {"b64_json": base64.b64encode(image).decode("ascii")}
                    for image in images
                ],
                **result,
            }
            with JOBS_LOCK:
                JOBS[job_id].update(status="completed", result=result_data, error=None)
        except Exception as error:
            log.exception("native image job failed")
            with JOBS_LOCK:
                JOBS[job_id].update(status="failed", error=str(error))

    EXECUTOR.submit(worker)
    return {
        "id": job_id,
        "status": "queued",
        "poll_url": state["poll_url"],
    }


def parse_native_request(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ImageRequestError("request body must be a JSON object")
    raw_prompt = payload.get("prompt")
    if not isinstance(raw_prompt, str) or not raw_prompt.strip():
        raise ImageRequestError("prompt is required")
    prompt, extra = parse_extra_args(raw_prompt)
    if not prompt:
        raise ImageRequestError("prompt is required")
    sample_params = payload.get("sample_params") or {}
    if not isinstance(sample_params, dict):
        raise ImageRequestError("sample_params must be an object")
    options = _options_from_extra(extra, payload, sample_params)
    width = payload.get("width")
    height = payload.get("height")
    width = align_dimension(width) if width is not None else None
    height = align_dimension(height) if height is not None else None
    images: list[bytes] = []
    if payload.get("init_image"):
        images.append(decode_base64_image(payload["init_image"]))
    ref_images = payload.get("ref_images") or []
    if not isinstance(ref_images, list):
        raise ImageRequestError("ref_images must be an array of base64 images")
    for ref in ref_images:
        images.append(decode_base64_image(ref))
    if len(images) > MAX_IMAGES:
        raise ImageRequestError(f"at most {MAX_IMAGES} images are supported per request")
    if payload.get("lora"):
        raise ImageRequestError("lora is not supported by the ComfyUI FLUX.3 workflow")
    return {
        "kind": "edit" if images else "generate",
        "prompt": prompt,
        "width": width,
        "height": height,
        "images": images,
        **options,
    }


def _start_comfy() -> subprocess.Popen[bytes]:
    for directory in (COMFY_INPUT_DIR, COMFY_OUTPUT_DIR, COMFY_TEMP_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        COMFY_MAIN,
        "--listen",
        "127.0.0.1",
        "--port",
        str(COMFY_PORT),
        "--extra-model-paths-config",
        COMFY_EXTRA_CONFIG,
        "--input-directory",
        str(COMFY_INPUT_DIR),
        "--output-directory",
        str(COMFY_OUTPUT_DIR),
        "--temp-directory",
        str(COMFY_TEMP_DIR),
        "--disable-auto-launch",
        *COMFY_EXTRA_ARGS,
    ]
    process = subprocess.Popen(command, cwd=str(Path(COMFY_MAIN).parent))
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"ComfyUI exited during startup with code {process.returncode}"
            )
        try:
            response = httpx.get(COMFY_URL + "/system_stats", timeout=2.0)
            if response.status_code == 200:
                return process
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    process.terminate()
    raise RuntimeError("ComfyUI did not become ready in time")


@asynccontextmanager
async def lifespan(_: FastAPI) -> Iterator[None]:
    global COMFY_PROC
    watcher: asyncio.Task[None] | None = None

    async def watch(proc: subprocess.Popen[bytes]) -> None:
        while proc.poll() is None:
            await asyncio.sleep(2)
        log.error("ComfyUI exited with code %s; restarting container", proc.returncode)
        os._exit(1)

    if COMFY_SPAWN:
        COMFY_PROC = await asyncio.to_thread(_start_comfy)
        log.info("ComfyUI ready at %s", COMFY_URL)
        watcher = asyncio.create_task(watch(COMFY_PROC))
    try:
        yield
    finally:
        if watcher is not None:
            watcher.cancel()
        if COMFY_PROC is not None:
            COMFY_PROC.terminate()
            try:
                await asyncio.to_thread(COMFY_PROC.wait, 15)
            except Exception:
                COMFY_PROC.kill()
            COMFY_PROC = None


APP = FastAPI(title="SparkStack image API", version="1.0", lifespan=lifespan)


@APP.get("/health")
def health() -> dict[str, Any]:
    try:
        response = httpx.get(COMFY_URL + "/system_stats", timeout=5.0)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise HTTPException(503, f"ComfyUI is not ready: {error}") from error
    return {"status": "ok"}


@APP.post("/v1/images/generations")
def generations(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(400, "request body must be a JSON object")
    raw_prompt = body.get("prompt")
    if not isinstance(raw_prompt, str) or not raw_prompt.strip():
        raise HTTPException(400, "prompt is required")
    try:
        prompt, extra = parse_extra_args(raw_prompt)
        if not prompt:
            raise ImageRequestError("prompt is required")
        if body.get("size"):
            width, height = parse_size(str(body["size"]))
        else:
            width = align_dimension(body.get("width", 1024))
            height = align_dimension(body.get("height", 1024))
        options = _options_from_extra(extra, body)
        params = {
            "kind": "generate",
            "prompt": prompt,
            "width": width,
            "height": height,
            "images": [],
            **options,
        }
        result = run_job_sync(params)
    except ImageRequestError as error:
        raise HTTPException(400, str(error)) from error
    except TimeoutError as error:
        raise HTTPException(504, str(error)) from error
    except Exception as error:
        raise HTTPException(500, str(error)) from error
    return {"created": int(time.time()), "data": result["images"]}


@APP.post("/v1/images/edits")
def edits(
    prompt: Annotated[str, Form()],
    image: Annotated[list[UploadFile] | None, File()] = None,
    image_array: Annotated[list[UploadFile] | None, File(alias="image[]")] = None,
    size: Annotated[str | None, Form()] = None,
    response_format: Annotated[str | None, Form()] = None,
    model: Annotated[str | None, Form()] = None,
    n: Annotated[int | None, Form()] = None,
    quality: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    del model
    if response_format not in (None, "", "b64_json"):
        raise HTTPException(400, "only response_format=b64_json is supported")
    uploads = [*(image or []), *(image_array or [])]
    if not uploads:
        raise HTTPException(400, "at least one image is required")
    if len(uploads) > MAX_IMAGES:
        raise HTTPException(400, f"at most {MAX_IMAGES} images are supported per request")
    try:
        prompt_clean, extra = parse_extra_args(prompt)
        if not prompt_clean:
            raise ImageRequestError("prompt is required")
        if size:
            width, height = parse_size(size)
        else:
            width = height = None
        image_data: list[bytes] = []
        for upload in uploads:
            upload.file.seek(0)
            data = upload.file.read()
            if not data:
                raise ImageRequestError("image field is empty")
            try:
                with Image.open(io.BytesIO(data)) as check:
                    check.verify()
            except Exception as error:
                raise ImageRequestError(f"invalid image upload: {error}") from error
            image_data.append(data)
        options = _options_from_extra(extra, {"n": n, "quality": quality})
        params = {
            "kind": "edit",
            "prompt": prompt_clean,
            "width": width,
            "height": height,
            "images": image_data,
            **options,
        }
        result = run_job_sync(params)
    except ImageRequestError as error:
        raise HTTPException(400, str(error)) from error
    except TimeoutError as error:
        raise HTTPException(504, str(error)) from error
    except Exception as error:
        raise HTTPException(500, str(error)) from error
    return {"created": int(time.time()), "data": result["images"]}


@APP.post("/sdcpp/v1/img_gen")
def img_gen(body: dict[str, Any]) -> dict[str, Any]:
    try:
        params = parse_native_request(body)
    except ImageRequestError as error:
        raise HTTPException(400, str(error)) from error
    return submit_job(params)


@APP.get("/sdcpp/v1/job")
def job_status_query(job_id: str = Query(..., alias="id")) -> dict[str, Any]:
    return job_status(job_id)


@APP.get("/sdcpp/v1/jobs/{job_id}")
def job_status(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        state = copy.deepcopy(JOBS.get(job_id))
    if state is None:
        raise HTTPException(404, f"unknown job {job_id}")
    return state


@APP.get("/sdapi/v1/loras")
def loras() -> dict[str, Any]:
    return {"loras": []}


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    port = int(os.environ.get("IMAGE_API_PORT", "8080"))
    uvicorn.run(APP, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
