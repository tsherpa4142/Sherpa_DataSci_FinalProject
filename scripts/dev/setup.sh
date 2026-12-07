#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export PIP_CACHE_DIR="$PWD/.runtime/pip"
export npm_config_cache="$PWD/.runtime/npm"
python3.11 -m venv .venv
.venv/bin/python -m pip install -r backend/pipeline/requirements.txt httpx python-dotenv
npm --prefix frontend ci
