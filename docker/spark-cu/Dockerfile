# syntax=docker/dockerfile:1
# Multi-stage CUDA 13 build of spark.cu (cloned from GitHub at build time).
ARG CUDA_VERSION=13.0.1

FROM nvcr.io/nvidia/cuda:${CUDA_VERSION}-devel-ubuntu24.04 AS builder
RUN apt-get update && apt-get install -y --no-install-recommends \
      git make g++ ca-certificates \
 && rm -rf /var/lib/apt/lists/*
ARG SPARK_CU_REPO=https://github.com/malvavisc0/spark.cu.git
ARG SPARK_CU_REF=bbf9aa918665dc7c16f114b1812d935794c04bfb
RUN git init /src \
 && git -C /src remote add origin "${SPARK_CU_REPO}" \
 && git -C /src fetch --depth 1 origin "${SPARK_CU_REF}" \
 && git -C /src checkout FETCH_HEAD
WORKDIR /src
ARG ARCH=sm_121a
RUN echo "spark.cu commit: $(git rev-parse HEAD)" \
 && make -j"$(nproc)" engine ARCH="${ARCH}"

FROM nvcr.io/nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu24.04 AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=builder /src/build/spark-cu /app/spark-cu
ENV LD_LIBRARY_PATH=/usr/local/cuda/lib64
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Default endpoint: NemoChonk-Nano-95B-A7B-Preview-Derisked-v2 + v12-crown + EAGLE-3 v10 crown + 512K context (SparkStack-safe).
# Compose mounts SparkStack's ./models directory at /models:ro and may override
# the command or flags via environment/command.
ENTRYPOINT ["/app/spark-cu"]
CMD ["--serve", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--model", "/models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2", \
     "--eagle3-mtp", "/models/sparkcu/eagle3_v10_crown.safetensors", \
     "--served-model-name", "sparkstack-chat", \
     "--preset", "v12-crown", \
     "--w1-bitplane-c", "0", \
     "--mtp", "4", "--batch-mtp", "8", \
     "--max-seq", "524288", "--max-batch", "8", \
     "--kv-tokens", "5242880"]
