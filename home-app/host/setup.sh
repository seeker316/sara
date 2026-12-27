#!/bin/bash
# Installs the SARA host service. install.sh and update.sh run this for you, as root.
set -euo pipefail
cd "$(dirname "$0")"
if ! dpkg -s bluez-alsa-utils alsa-utils rfkill >/dev/null 2>&1; then
  apt-get update
  apt-get install -y --no-install-recommends bluez bluez-alsa-utils alsa-utils rfkill
fi
install -D -m 755 sara_host.py /opt/sara/sara_host.py
install -D -m 755 wake.py /opt/sara/wake.py
./wake-install.sh || echo "\"Hey Sara\" was not installed. Everything else works. Run update.sh again to retry."
install -D -m 644 sara-host.service /etc/systemd/system/sara-host.service
install -D -m 644 bluealsa.conf /etc/systemd/system/bluealsa.service.d/sara.conf
rfkill unblock bluetooth
systemctl daemon-reload
systemctl disable --now bluealsa-aplay.service >/dev/null 2>&1 || true  # would play phone audio on the Pi
systemctl enable bluealsa.service sara-host.service >/dev/null 2>&1
systemctl restart bluealsa.service sara-host.service
systemctl --no-pager --lines 0 status bluealsa.service sara-host.service | grep -E "service -|Active:" || true
