#!/bin/bash
# Follow the camera's log over Wi-Fi: ./logs.sh [camera address]   (Ctrl+C stops it)
cd "$(dirname "$0")" || exit 1
ip="${1:-192.168.1.10}"
key=$(sed -n 's/.*CAMERA_TOKEN "\(.*\)"/\1/p' sara_cam/secrets.h)
headers=$(mktemp) && trap 'rm -f "$headers"' EXIT
next=0
while :; do
  if printf 'header = "X-Sara-Token: %s"\n' "$key" |
    curl -fsS -m 8 ${SARA_IFACE:+--interface "$SARA_IFACE"} -K - -D "$headers" "http://$ip/log?from=$next"
  then next=$(tr -d '\r' < "$headers" | sed -n 's/^X-Log-Next: //Ip')
  fi
  sleep 2
done
