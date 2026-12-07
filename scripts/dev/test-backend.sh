#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONPATH="$PWD/backend/pipeline"
exec .venv/bin/python -m pytest backend/pipeline/tests "$@"
