#!/bin/bash
# The test lab for voices and photos, plus SARA itself with an empty inventory. Ctrl+C stops both.
#   tests/lab/run.sh [backend folder]      (default: ~/sara-git/backend)
# Stop tests/local/run.sh first: they use the same ports.
set -euo pipefail
cd "$(dirname "$0")/../.."
backend=$(realpath "${1:-$HOME/sara-git/backend}") home=${XDG_CACHE_HOME:-$HOME/.cache}/sara-local
keys=${XDG_CONFIG_HOME:-$HOME/.config}/sara-local/keys.env
mkdir -p "$home/lab/photos" "$home/voices" "$(dirname "$keys")"
[ -e "$keys" ] || (umask 077; printf 'GEMINI_API_KEY=\nSARVAM_API_KEY=\nANTHROPIC_API_KEY=\n' > "$keys")
trap 'trap - EXIT INT TERM; kill $(jobs -p) 2>/dev/null || true; wait' EXIT INT TERM
eyes=$home/eyes
if [ -s "$eyes/Qwen3VL-4B-Instruct-Q4_K_M.gguf" ]; then  # the offline photo model, only for this computer
  nice "$eyes/llama/llama-server" -m "$eyes/Qwen3VL-4B-Instruct-Q4_K_M.gguf" --mmproj "$eyes/mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf" \
    --host 127.0.0.1 --port 18060 -c 8192 -np 1 ${SARA_EYES_OPTIONS:--t 6 -ngl 99} > "$eyes/log.txt" 2>&1 &
fi
SARA_VOICES_DIR=$home/voices SARA_LOCAL_DATA=$home/home-data SARA_SAMPLES=no SARA_KEYS=$keys tests/local/run.sh "$backend" &
until curl -s -o /dev/null http://127.0.0.1:18090/; do kill -0 $! || exit 1; sleep 0.5; done
printf 'The test lab:    http://localhost:18070\nKeys file:       %s\n\n' "$keys"
PYTHONPATH= PYTHONDONTWRITEBYTECODE=1 "$home/venv/bin/python" tests/lab/lab.py "$backend" "$home/lab" "$keys" &
wait
