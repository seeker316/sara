#!/bin/bash
# Why does music by voice not work? Run on the Pi: sudo ./check-music.sh
# Changes nothing and plays nothing. Shows no keys. It does show the last few things said to SARA.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./check-music.sh"; exit 1; }
docker compose exec -T api python3 - < server/check_music.py
