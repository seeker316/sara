#!/bin/bash
# Run on the Pi after new files arrive: sudo ./update.sh
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./update.sh"; exit 1; }
host/setup.sh
docker compose version >/dev/null 2>&1 && compose="docker compose" || compose="docker-compose"
$compose up -d --build
$compose ps
