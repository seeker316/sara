#!/bin/bash
# The Bluetooth speaker's microphone at 16 kHz (as installed) or 8 kHz. On the Pi: sudo ./mic-rate.sh 16   or   8
# 8 is for when 16 sounds garbled. The speaker disconnects for a moment. USB microphones always use 16 kHz.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./mic-rate.sh ${1:-16}"; exit 1; }
case "${1:-}" in
  16) rm -f /var/lib/sara/mic-8k ;;
  8) mkdir -p /var/lib/sara && touch /var/lib/sara/mic-8k ;;
  *) echo "Say 16 or 8: sudo ./mic-rate.sh 16"; exit 1 ;;
esac
host/setup.sh
echo "The Bluetooth microphone is now set to $1 kHz. Connect the speaker again if it does not come back in a minute."
