#!/bin/bash
# Started by sara-music.service: a small sound server, and Spotify's player "Soloist" on top of it.
cd "$(dirname "$0")"
rm -f "$XDG_RUNTIME_DIR/sound"
pipewire -c "$PWD/pipewire.conf" &
for _ in $(seq 50); do [ -S "$XDG_RUNTIME_DIR/pipewire-0" ] && break; sleep 0.1; done
wireplumber &
sleep 2
./soloist --device-name "${SARA_MUSIC_NAME:-SARA}" --data-dir "$STATE_DIRECTORY" --cache-dir "$CACHE_DIRECTORY" \
  --cache-size 300 --initial-volume 40 --ws 127.0.0.1:9090 &
player=$!
wait -n -p ended
code=$?
# 10: this build is older than 90 days. The Music page then asks for update.sh.
[ "${ended:-}" = "$player" ] && [ $code = 10 ] && touch "$STATE_DIRECTORY/expired"
kill $(jobs -p) 2>/dev/null
[ $code = 0 ] && code=1
exit $code
