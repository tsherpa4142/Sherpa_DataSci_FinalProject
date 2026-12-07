#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
repo="$PWD"
mkdir -p .runtime/tmp
export TMPDIR="$PWD/.runtime/tmp"
if [[ ! -x "$repo/.venv/bin/python" ]]; then
  echo "Run npm run setup first." >&2
  exit 1
fi
if [[ "$("$repo/.venv/bin/python" -c 'import sys; sys.path.insert(0,"scripts"); import load_settings, config; print(config.DATABASE_MODE)')" == "local" ]]; then
  "$repo/.venv/bin/python" scripts/database/local_postgres.py start
fi

port="$(node -e 'const fs=require("fs");const s=fs.existsSync(".env")?fs.readFileSync(".env","utf8"):"";console.log(s.match(/^REVIEW_API_PORT=([0-9]+)$/m)?.[1]||"8011")')"
api_pid=""
model_pid=""

if curl -fsS --max-time 1 "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
  echo "review API already running at http://127.0.0.1:${port}"
else
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port ${port} is in use, but the review API is not healthy. Stop that process, then run npm run dev again." >&2
    exit 1
  fi
  echo "review API starting at http://127.0.0.1:${port}"
  api_args=()
  if [[ -f "$repo/.env" ]]; then api_args=(--env-file "$repo/.env"); fi
  "$repo/.venv/bin/python" -m uvicorn --app-dir "$repo/backend/pipeline" review_api:app --host 127.0.0.1 --port "$port" "${api_args[@]}" &
  api_pid=$!
fi

model_server="$("$repo/.venv/bin/python" -c 'from dotenv import dotenv_values; print((dotenv_values(".env").get("CVSCAN_API_URL") or "").rstrip("/"))')"
if [[ -x "$repo/.venv-model/bin/python" && ( -z "$model_server" || "$model_server" == "http://127.0.0.1:8012" ) ]]; then
  if health="$(curl -fsS --max-time 1 http://127.0.0.1:8012/health 2>/dev/null)"; then
    echo "SAM 3 already running: ${health}"
  else
    if lsof -nP -iTCP:8012 -sTCP:LISTEN >/dev/null 2>&1; then
      echo "Port 8012 is in use, but SAM 3 /health did not respond. Stop that process, then run npm run dev again." >&2
      exit 1
    fi
    bash scripts/dev/dev-model.sh &
    model_pid=$!
    echo "SAM 3 worker starting (pid ${model_pid})"
    ready=""
    for _ in $(seq 1 40); do
      if health="$(curl -fsS --max-time 1 http://127.0.0.1:8012/health 2>/dev/null)"; then
        echo "SAM 3 ready: ${health}"
        ready=1
        break
      fi
      if ! kill -0 "$model_pid" 2>/dev/null; then
        echo "SAM 3 worker exited before it became healthy." >&2
        exit 1
      fi
      sleep 0.5
    done
    if [[ -z "$ready" ]]; then
      echo "SAM 3 worker did not answer /health on port 8012." >&2
      exit 1
    fi
  fi
else
  echo "SAM 3 local worker not started. CVSCAN_API_URL=${model_server:-<unset>}" >&2
fi

cleanup() {
  if [[ -n "$api_pid" ]]; then kill "$api_pid" 2>/dev/null || true; fi
  if [[ -n "$model_pid" ]]; then kill "$model_pid" 2>/dev/null || true; fi
}
trap cleanup EXIT
npm --prefix frontend run dev
