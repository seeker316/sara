#!/bin/bash
# SARA on this computer, with made-up items and no Pi or Jetson. Ctrl+C stops it.
#   tests/local/run.sh [backend folder]      (default: ~/sara-git/backend)
# Needs Docker, uv, and the "sara" image (docker build -t sara . in the app folder).
set -euo pipefail
cd "$(dirname "$0")/../.."
app=$PWD backend=$(realpath "${1:-$HOME/sara-git/backend}") home=${XDG_CACHE_HOME:-$HOME/.cache}/sara-local
unset PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=ignore
data=${SARA_LOCAL_DATA:-$home/data}
mkdir -p "$data"
if [ ! -x "$home/venv/bin/python" ]; then
  uv venv -q -p 3.12 "$home/venv"
  uv pip install -q -p "$home/venv/bin/python" -r "$backend/pyproject.toml"
fi
trap 'trap - EXIT INT TERM; docker rm -f sara-screen >/dev/null 2>&1 || true; kill $(jobs -p) 2>/dev/null || true' EXIT INT TERM
wait_for() { for _ in $(seq 100); do curl -s -o /dev/null "$1" && return; sleep 0.2; done; echo "$1 did not start"; exit 1; }

"$home/venv/bin/python" tests/local/backend.py "$backend" 18000 "$data" &
wait_for http://127.0.0.1:18000/health
[ "${SARA_SAMPLES:-yes}" = no ] || "$home/venv/bin/python" tests/local/seed.py http://127.0.0.1:18000
SARA_HOST=127.0.0.1 SARA_PORT=18080 SARA_DB="$data/pi.db" SARA_TOKEN=local \
  SARA_BACKEND_URL=http://127.0.0.1:18000 SARA_BACKEND_TOKEN=local python3 server/sara_api.py &
wait_for http://127.0.0.1:18080/phone
docker run --rm --name sara-screen --network host --user "$(id -u):$(id -g)" \
  -e SARA_API_URL=http://127.0.0.1:18080 -e SARA_TOKEN=local -e SARA_PHONE_URL=http://localhost:18080 -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$app/hmi/app.py:/app/app.py:ro" -v "$app/hmi/look.py:/app/look.py:ro" -v "$app/hmi/lofi.py:/app/lofi.py:ro" -v "$app/hmi/wallpapers:/app/wallpapers:ro" -v "$app/hmi/emoji:/app/emoji:ro" -v "$app/server/emojis.py:/app/emojis.py:ro" \
  -v "$app/tests/local/panel.py:/app/panel.py:ro" -v /etc/localtime:/etc/localtime:ro sara python3 app.py &
wait_for http://127.0.0.1:18090/
printf '\nThe Pi screen:   http://localhost:18090\nThe phone page:  http://localhost:18080/phone#k=local\n\n'
wait
