#!/bin/bash
# Installs the SARA host service. install.sh and update.sh run this for you, as root.
set -euo pipefail
cd "$(dirname "$0")"
if ! dpkg -s bluez-alsa-utils alsa-utils rfkill >/dev/null 2>&1; then
  apt-get update
  apt-get install -y --no-install-recommends bluez bluez-alsa-utils alsa-utils rfkill
fi
install -D -m 755 sara_host.py /opt/sara/sara_host.py
install -D -m 644 player.py /opt/sara/player.py
install -D -m 755 wake.py /opt/sara/wake.py
./wake-install.sh || echo "\"Hey Sara\" was not installed. Everything else works. Run update.sh again to retry."
./music-install.sh || echo "SARA is not a Spotify speaker yet. Everything else works. Run update.sh again to retry."
install -D -m 644 sara-host.service /etc/systemd/system/sara-host.service
sound=/etc/systemd/system/bluealsa.service.d/sara.conf
wanted=$(mktemp) && trap 'rm -f "$wanted"' EXIT
if [ -e /var/lib/sara/mic-8k ]; then sed 's/-c mSBC/-c -mSBC/' bluealsa.conf; else cat bluealsa.conf; fi > "$wanted"
cmp -s "$wanted" $sound && same=1 || same=
install -D -m 644 "$wanted" $sound
rfkill unblock bluetooth
systemctl daemon-reload
systemctl disable --now bluealsa-aplay.service >/dev/null 2>&1 || true  # would play phone audio on the Pi
systemctl enable bluealsa.service sara-host.service >/dev/null 2>&1
# Restarting bluealsa disconnects the speaker, so only when its settings changed.
if [ "$same" ] && systemctl is-active --quiet bluealsa.service; then :; else systemctl restart bluealsa.service; fi
systemctl restart sara-host.service
systemctl --no-pager --lines 0 status bluealsa.service sara-host.service | grep -E "service -|Active:" || true
