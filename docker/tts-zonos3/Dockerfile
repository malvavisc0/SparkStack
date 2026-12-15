# ZONOS3-Mini native ggml server (CPU only — no GPU/CUDA dependency).
# Audio is synthesized at 44.1 kHz mono; no Marlin/NVFP4 kernels or driver
# updates are involved. The model files are mounted at runtime from
# models/tts/ZONOS3-Mini/gguf, mirroring the upstream servers/ggml layout.

ARG ZONOS3_REF=77a3bafdeb2eb2b99d1c15d2bf3339b6062bfc74

FROM rust:1.98-bookworm AS builder
ARG ZONOS3_REF
RUN apt-get update && apt-get install -y --no-install-recommends \
      git cmake ninja-build build-essential ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git init /src \
 && cd /src \
 && git remote add origin https://github.com/Zyphra/ZONOS3-Mini.git \
 && git fetch --depth 1 origin "$ZONOS3_REF" \
 && git checkout -q FETCH_HEAD \
 && git submodule update --init --recursive --depth 1 \
 && cmake -S /src/servers/ggml -B /src/servers/ggml/build -G Ninja \
      -DCMAKE_BUILD_TYPE=Release \
 && cmake --build /src/servers/ggml/build -j --target zonos3-server

FROM debian:bookworm-slim AS tts-zonos3-runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl ffmpeg libgomp1 libstdc++6 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=builder /src/servers/ggml/build/zonos3-server /usr/local/bin/zonos3-server
COPY --from=builder /src/servers/ggml/build/ggml/src/libggml*.so* /usr/local/lib/
RUN ldconfig
ENV LD_LIBRARY_PATH=/usr/local/lib
EXPOSE 8000
