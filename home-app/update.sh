#!/bin/bash
# Run on the Pi after new files arrive: sudo ./update.sh
set -euo pipefail
cd "$(dirname "$0")"
docker compose version >/dev/null 2>&1 && compose="docker compose" || compose="docker-compose"
$compose up -d --build
$compose ps
