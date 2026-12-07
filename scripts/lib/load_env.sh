#!/usr/bin/env bash
# Shared environment loader for local scripts (repo-root .env).
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

_preset_hf="${HF_TOKEN:-}"
_preset_cvscan="${CVSCAN_DIR:-}"

if [ -f "$REPO_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$REPO_DIR/.env"
  set +a
fi

[ -n "$_preset_hf" ] && export HF_TOKEN="$_preset_hf"
[ -n "$_preset_cvscan" ] && export CVSCAN_DIR="$_preset_cvscan"