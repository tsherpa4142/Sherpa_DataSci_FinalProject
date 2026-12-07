#!/usr/bin/env bash
# Check for duplicate geometry, then classify questionable outlines.
set -euo pipefail

. "$(dirname "$0")/../lib/load_env.sh"

if [ -z "${ANTHROPIC_API_KEY:-}" ]; then
  echo "The image review key ANTHROPIC_API_KEY is empty — add it to the repo-root .env first." >&2
  exit 1
fi

cd "$REPO_DIR/backend/pipeline"

echo "=== Step 1/2: duplicate cleanup (geometric merge + image check) ==="
"$REPO_DIR/.venv/bin/python" dedup_confirmed.py

echo ""
echo "=== Step 2/2: building triage (check each confirmed footprint) ==="
"$REPO_DIR/.venv/bin/python" ai_triage.py "$@"

echo ""
echo "Done. Dismiss flags in the review app after reviewing suggestions."