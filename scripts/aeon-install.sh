#!/usr/bin/env bash
# Download the pinned AEON4 chat model and its DFlash2 drafter.
#
#   models/aeon/AEON4-35B-A3B-LIBERATED-NVFP4   AEON-7 NVFP4 fine-tune (~68 GB)
#   models/aeon/Qwen4-35B-A3B-DFlash2          incoai DFlash2 drafter (~755 MB)
#
# Both repositories are public; HF_TOKEN is used when present. Downloads resume
# where they left off. Revisions are pinned by default for reproducible boxes.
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

MODEL_REPO="${AEON4_REPO:-AEON-7/AEON4-35B-A3B-LIBERATED-NVFP4}"
MODEL_REV="${AEON4_REV:-143463c67b3bdce6f350287525394b31481279a2}"
DRAFT_REPO="${DRAFT_REPO:-incoai/Qwen4-35B-A3B-DFlash2}"
DRAFT_REV="${DRAFT_REV:-c5a9152602aa9af9165e518f1df3aa09688217fe}"

MODEL_DIR="$ROOT/models/aeon/AEON4-35B-A3B-LIBERATED-NVFP4"
DRAFT_DIR="$ROOT/models/aeon/Qwen4-35B-A3B-DFlash2"
mkdir -p "$MODEL_DIR" "$DRAFT_DIR"

if command -v hf >/dev/null 2>&1; then
  HF=(hf)
elif command -v uvx >/dev/null 2>&1; then
  HF=(uvx --from 'huggingface_hub[cli]' hf)
else
  printf 'error: hf CLI or uvx is required to download AEON4 models\n' >&2
  exit 1
fi

echo "aeon4: downloading $MODEL_REPO @ $MODEL_REV"
"${HF[@]}" download "$MODEL_REPO" --revision "$MODEL_REV" --local-dir "$MODEL_DIR"
echo "aeon4: downloading $DRAFT_REPO @ $DRAFT_REV"
"${HF[@]}" download "$DRAFT_REPO" --revision "$DRAFT_REV" --local-dir "$DRAFT_DIR"
echo "aeon4: model and drafter ready under models/aeon/"
