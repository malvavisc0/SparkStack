# ComfyUI v0.41.0 running FLUX.3 Image Klein (NVFP4 default) on the GB10.
# Based on the validated DGX Spark recipe: NVIDIA PyTorch 26.07 for GB10,
# stock ComfyUI commit, plus a small FastAPI adapter preserving the
# SparkStack image API on port 8080.

FROM nvcr.io/nvidia/pytorch:26.07-py3@sha256:2140e699b3beaf7f96a0081fd9c9406bc3832b435cdb60dfa2d261f7d2f34a1c
ARG COMFYUI_REF=98cc0bf84b7cb1383654c5b402e7612d875d6d22
RUN git clone https://github.com/comfyanonymous/ComfyUI /opt/ComfyUI \
 && git -C /opt/ComfyUI checkout "$COMFYUI_REF" \
 && grep -v -E '^(torch|torchvision)$' /opt/ComfyUI/requirements.txt > /tmp/req.txt \
 && PIP_CONSTRAINT= pip install --no-cache-dir -r /tmp/req.txt \
 && PIP_CONSTRAINT= pip install --no-cache-dir fastapi uvicorn python-multipart \
 && python3 -c "import torch; assert 'nv26.07' in torch.__version__, torch.__version__"
COPY docker/comfyui/image_api.py /opt/sparkstack/image_api.py
WORKDIR /opt/ComfyUI
EXPOSE 8080
CMD ["python3", "/opt/sparkstack/image_api.py"]
