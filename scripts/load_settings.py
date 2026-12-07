"""Load repo-root ``.env`` and add ``backend/pipeline`` to ``sys.path`` for CLI scripts.

Imported by every module under ``scripts/database``, ``scripts/data``, and
``scripts/scan``. Each CLI prepends ``scripts/`` to ``sys.path`` before importing this module.
"""
from pathlib import Path
import sys
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "backend" / "pipeline"))
