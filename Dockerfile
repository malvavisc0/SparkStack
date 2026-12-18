# ============================================================================
# SparkStack — one Dockerfile for the llama.cpp services. Compose picks a target:
#
#   target          service(s)                        profile
#   ──────────────  ────────────────────────────────  ──────────
#   llama-runtime   d1-decide, embeddings, reranker   utility
#   tools-runtime   tools (one-shot downloads/bench)  tools
#
# Chat + vision is NOT built here: it runs the prebuilt AEON4 vLLM image
# (profile `llm` in docker-compose.yaml; install: scripts/aeon-install.sh). The
# WhisperX,
# ZONOS3-Mini TTS and ComfyUI/FLUX.3 image services build from their own
# Dockerfiles under docker/.
#
# Compiled for GB10 (sm_121) / CUDA 13.
# Update everything: ./sparkstack.sh update  (pulls fresh bases, rebuilds)
# ============================================================================

# CUDA_ARCH: GB10 is Blackwell sm_121 — use "121a-real" (real-arch SASS, no PTX).
ARG CUDA_ARCH=121a-real
ARG LLAMA_REF=master   # any commit >= llama.cpp PR #29818 (provides /v1/systemone)


# ── llama.cpp ───────────────────────────────────────────────────────────────

FROM nvcr.io/nvidia/cuda:13.0.1-devel-ubuntu24.04 AS build-base
# The libcuda.so.1 stub symlink lets the linker resolve the driver API without
# a GPU at build time; the nvidia toolkit mounts the real driver at runtime.
RUN apt-get update && apt-get install -y --no-install-recommends \
      git cmake ninja-build build-essential libcurl4-openssl-dev ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/local/cuda/lib64/stubs/libcuda.so /usr/local/cuda/lib64/stubs/libcuda.so.1

FROM build-base AS llama-builder
ARG CUDA_ARCH LLAMA_REF
ADD https://github.com/ggml-org/llama.cpp/archive/${LLAMA_REF}.tar.gz /tmp/llama.tar.gz
RUN mkdir -p /src && tar -xzf /tmp/llama.tar.gz -C /src --strip-components=1 \
 && cmake -S /src -B /src/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DGGML_CUDA=ON \
      -DCMAKE_CUDA_ARCHITECTURES=${CUDA_ARCH} \
      -DGGML_NATIVE=ON \
      -DGGML_CUDA_FA_ALL_QUANTS=ON \
      -DLLAMA_CURL=ON \
      -DLLAMA_BUILD_TESTS=OFF \
      -DLLAMA_BUILD_EXAMPLES=OFF \
      -DCMAKE_EXE_LINKER_FLAGS="-Wl,-rpath-link,/usr/local/cuda/lib64/stubs" \
 && cmake --build /src/build -j --target llama-server

# CUDA runtime base (not plain ubuntu): libggml-cuda needs libcudart/libcublas/
# libnccl, which only the CUDA runtime images ship.
FROM nvcr.io/nvidia/cuda:13.0.1-runtime-ubuntu24.04 AS llama-runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
      libcurl4 libgomp1 curl ca-certificates ffmpeg \
 && rm -rf /var/lib/apt/lists/*
COPY --from=llama-builder /src/build/bin/ /opt/llama/bin/
ENV PATH=/opt/llama/bin:$PATH \
    LD_LIBRARY_PATH=/opt/llama/bin
EXPOSE 8080
# no ENTRYPOINT: every compose command names the binary (llama-server …)

FROM llama-runtime AS tools-runtime
RUN apt-get update && apt-get install -y --no-install-recommends python3-pip \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --break-system-packages --no-cache-dir 'huggingface_hub[cli]'
ENTRYPOINT []
