"""SAM 3 model worker HTTP app (Python FastAPI + Uvicorn, port 8012).

Endpoints: ``GET /health``, ``POST /detect`` (multipart JPEG, ``mode=satellite``).
Delegates inference to ``sam3_service.py``. No database access.
"""
from pathlib import Path
import os
import threading

from fastapi import FastAPI, File, HTTPException, Query, UploadFile

app = FastAPI(title="Ann Arbor Segmentation")
MAX_IMAGE_BYTES = 25_000_000
INFERENCE_LOCK = threading.Lock()


def checkpoint():
    """Resolve the configured checkpoint directory when its model config exists."""
    raw = os.getenv("SAM3_MODEL_DIR", "").strip()
    path = Path(raw).expanduser() if raw else None
    return path if path and path.is_dir() and (path / "config.json").is_file() else None


@app.get("/health")
def health():
    """Report checkpoint and device status without loading the model weights."""
    device = "unknown"
    model_loaded = False
    try:
        from sam3_service import active_device, _model

        device = active_device()
        model_loaded = _model is not None
    except Exception:
        pass
    return {
        "configured": checkpoint() is not None,
        "weights_downloaded_by_service": False,
        "device": device,
        "model_loaded": model_loaded,
        "sam3_device_env": os.getenv("SAM3_DEVICE", ""),
    }


@app.post("/detect")
def detect(file: UploadFile = File(...), mode: str = Query("satellite", pattern="^(satellite|streetview)$"),
           engine: str = Query("sam3", pattern="^sam3$")):
    """Validate the upload and serialize inference through the shared model."""
    if not checkpoint():
        raise HTTPException(503, "Set SAM3_MODEL_DIR to an approved, locally installed SAM 3 model snapshot.")
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(415, "An image is required.")
    image = file.file.read(MAX_IMAGE_BYTES + 1)
    if not image or len(image) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "The image is empty or too large.")
    try:
        from sam3_service import run_detection
        # The model instance and device settings are shared across requests.
        with INFERENCE_LOCK:
            return {**run_detection(image, mode=mode), "engine": engine}
    except ImportError as exc:
        raise HTTPException(503, "Install the optional SAM 3 worker dependencies.") from exc
    except RuntimeError as exc:
        raise HTTPException(503, "SAM 3 could not load or run. Check model files and GPU/MPS memory.") from exc
