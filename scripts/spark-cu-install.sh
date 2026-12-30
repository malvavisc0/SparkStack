#!/usr/bin/env bash
# Download the spark.cu chat model (NemoChonk-Nano-95B-A7B-Preview-Derisked-v2) and its EAGLE-3 drafter.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
fi
[ -n "${HF_TOKEN:-}" ] && export HF_TOKEN

MODEL_REPO="${SPARK_CU_MODEL_REPO:-malvavisc0/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2}"
MODEL_REV="${SPARK_CU_MODEL_REV:-1b12f6ff8f5544e7e19905e3f7358da3852d8cd3}"
# SPARK_CU_MODEL is the container path docker-compose.yaml passes to --model;
# its basename is the directory fetched under models/.
MODEL_NAME="$(basename "${SPARK_CU_MODEL:-/models/NemoChonk-Nano-95B-A7B-Preview-Derisked-v2}")"
MODEL_DIR="$ROOT/models/$MODEL_NAME"
EAGLE3_REPO="${SPARK_CU_EAGLE3_REPO:-andginja/Mistral-5-Nano-95B-A7B-EAGLE3-3Tap}"
EAGLE3_REV="${SPARK_CU_EAGLE3_REV:-e325da650245f97866c5aa6b0e2398cf08d0e470}"
# SPARK_CU_EAGLE3_FILE is the container path docker-compose.yaml passes to
# --eagle3-mtp; its basename is the file fetched into models/sparkcu/.
EAGLE3_FILE="$(basename "${SPARK_CU_EAGLE3_FILE:-/models/sparkcu/eagle3_v10_crown.safetensors}")"
EAGLE3_DIR="$ROOT/models/sparkcu"
mkdir -p "$MODEL_DIR" "$EAGLE3_DIR"

if command -v hf >/dev/null 2>&1; then
  HF=(hf)
elif command -v uvx >/dev/null 2>&1; then
  HF=(uvx --from 'huggingface_hub[cli]' hf)
else
  printf 'error: hf CLI or uvx is required to download spark.cu models\n' >&2
  exit 1
fi

echo "spark-cu: downloading $MODEL_REPO @ $MODEL_REV"
"${HF[@]}" download "$MODEL_REPO" --revision "$MODEL_REV" --local-dir "$MODEL_DIR"
echo "spark-cu: downloading $EAGLE3_REPO/$EAGLE3_FILE @ $EAGLE3_REV"
"${HF[@]}" download "$EAGLE3_REPO" "$EAGLE3_FILE" --revision "$EAGLE3_REV" --local-dir "$EAGLE3_DIR"
echo "spark-cu: model and drafter ready under models/$MODEL_NAME and models/sparkcu/"
