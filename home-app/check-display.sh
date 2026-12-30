#!/bin/bash
# Records what the Pi is sending to the panel: sudo ./check-display.sh
cd "$(dirname "$0")" || exit 1
out="display-check-$(date +%H%M%S).txt"
{
  date
  docker ps -a
  docker logs --tail 50 sara-hmi-1
  for f in clients state framebuffer; do echo "=== $f"; cat /sys/kernel/debug/dri/0/$f; done
  echo "=== kernel"; dmesg | grep -iE "dsi|panel|drm|vc4|v3d|gpu|cma|oom|voltage" | tail -40
  grep -i cma /proc/meminfo
  vcgencmd get_throttled
} > "$out" 2>&1
chown pi: "$out"
echo "Saved $out"
