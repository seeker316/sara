#!/bin/bash
# Run once on the Pi: sudo ./spotify-key.sh
# Saves your Soloist key from https://developer.spotify.com/dashboard/soloist (needs Spotify Premium).
# The prompt is hidden. The key stays in /var/lib/sara-music on this Pi, where only the player can read it.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./spotify-key.sh"; exit 1; }
player=/opt/sara/music/soloist state=/var/lib/sara-music
[ -x $player ] || { echo "Spotify's player is not installed yet. Run sudo ./update.sh first."; exit 1; }
systemctl stop sara-music.service
trap 'systemctl start sara-music.service' EXIT
HOME=$state runuser -u sara-music -- $player setup-api-key --data-dir $state
touch $state/key-saved
echo "Saved. In the Spotify app, play a song, tap the devices icon and pick SARA."
