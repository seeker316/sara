#!/bin/bash
# Build the camera software and send it over Wi-Fi: ./update-wifi.sh [camera address]
set -euo pipefail
cd "$(dirname "$0")"
ip="${1:-192.168.1.10}"
cli=/opt/arduino-ide/resources/app/lib/backend/resources/arduino-cli
[ "${SKIP_BUILD:-}" ] || "$cli" --config-file ~/.arduinoIDE/arduino-cli.yaml compile \
  --fqbn esp32:esp32:esp32cam:PartitionScheme=min_spiffs --output-dir build sara_cam
key=$(sed -n 's/.*CAMERA_TOKEN "\(.*\)"/\1/p' sara_cam/secrets.h)
# The key goes in through standard input so it never shows in the process list.
printf 'header = "X-Sara-Token: %s"\nheader = "Expect:"\n' "$key" |
  curl -fsS -m 120 ${SARA_IFACE:+--interface "$SARA_IFACE"} -K - \
    --data-binary @build/sara_cam.ino.bin "http://$ip/update"
echo
