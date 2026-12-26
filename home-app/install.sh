#!/bin/bash
# Run on the Raspberry Pi, from the SARA folder: sudo ./install.sh
# Installs Docker, then builds and starts SARA. Docker restarts it at every boot.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./install.sh"; exit 1; }
getent hosts deb.debian.org >/dev/null || { echo "The Pi has no internet. Connect Wi-Fi first."; exit 1; }

# The Pi has no clock battery; a wrong date breaks downloads and expiry dates.
for _ in $(seq 30); do
  [ "$(timedatectl show -p NTPSynchronized --value)" = yes ] && break
  sleep 1
done
[ "$(timedatectl show -p NTPSynchronized --value)" = yes ] || { echo "The clock has not synced yet. Try again in a minute."; exit 1; }

apt-get update
apt-get install -y docker.io docker-compose
systemctl enable --now docker
host/setup.sh
docker compose version >/dev/null 2>&1 && compose="docker compose" || compose="docker-compose"
$compose build
$compose up -d
$compose ps
