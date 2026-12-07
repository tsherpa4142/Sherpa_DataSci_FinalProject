#!/usr/bin/env bash
# Start the local SAM 3 worker for Ann Arbor imagery.
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p .runtime/tmp .runtime/huggingface
export TMPDIR="$PWD/.runtime/tmp"
export HF_HOME="$PWD/.runtime/huggingface"
export HF_HUB_OFFLINE=1
export PYTORCH_ENABLE_MPS_FALLBACK=1

# Load SAM3_* / HF_* from .env into the process env before defaults.
if [[ -f .env ]]; then
  while IFS= read -r line; do
    case "$line" in
      SAM3_*|HF_*|HUGGING_FACE_*) export "$line" ;;
    esac
  done < <(grep -E '^(SAM3_|HF_|HUGGING_FACE_)[A-Z0-9_]*=' .env || true)
fi

# Run one downscaled pass per crop.
export SAM3_SAT_TILING=0
export SAM3_SAT_MAX_DIM=768
export SAM3_SYSTEM_FRIENDLY=0
export SAM3_SAT_SKIP_VEHICLE_FILTER="${SAM3_SAT_SKIP_VEHICLE_FILTER:-1}"
export SAM3_SAT_MIN_BUILDING_AREA_FRAC="${SAM3_SAT_MIN_BUILDING_AREA_FRAC:-0.00015}"
export SAM3_SAT_CONF="${SAM3_SAT_CONF:-0.18}"
export SAM3_SAT_MAX_BBOX_FRACTION="${SAM3_SAT_MAX_BBOX_FRACTION:-0.35}"
export SAM3_SAT_MASK_THRESHOLD="${SAM3_SAT_MASK_THRESHOLD:-0.35}"
export SAM3_SAT_TILE_OVERLAP="${SAM3_SAT_TILE_OVERLAP:-0.22}"
export SAM3_MAX_BUILDINGS="${SAM3_MAX_BUILDINGS:-800}"

# Use the Apple GPU by default when the environment supplies no device setting.
export SAM3_DEVICE="${SAM3_DEVICE:-mps}"

runner="${SAM3_PYTHON:-.venv-model/bin/python}"
if [[ ! -x "$runner" ]]; then
  echo "Set up the optional SAM 3 environment as described in README.md." >&2
  exit 1
fi
echo "sam3: starting on SAM3_DEVICE=${SAM3_DEVICE} sat_conf=${SAM3_SAT_CONF} tiling=${SAM3_SAT_TILING} max_dim=${SAM3_SAT_MAX_DIM}" >&2
set --
if [[ -f .env ]]; then set -- --env-file "$PWD/.env"; fi
exec "$runner" -m uvicorn --app-dir backend/model_service app:app --host 127.0.0.1 --port 8012 "$@"
