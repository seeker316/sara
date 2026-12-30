#!/bin/bash
# SARA as a speaker in the Spotify app: Spotify's own player "Soloist" and the small sound server it needs.
# setup.sh runs this. Spotify's builds stop after 90 days, so each run of update.sh fetches a newer one if there is one.
# Using it means accepting Spotify's terms: https://developer.spotify.com/documentation/soloist
set -euo pipefail
cd "$(dirname "$0")"
target=/opt/sara/music state=/var/lib/sara-music
url=https://soloist-builds.spotifycdn.com/soloist_release_arm64.tar.gz
[ "$(uname -m)" = aarch64 ] || { echo "Needs 64-bit Raspberry Pi OS."; exit 1; }
if ! dpkg -s pipewire wireplumber libatomic1 >/dev/null 2>&1; then
  apt-get update
  apt-get install -y --no-install-recommends pipewire wireplumber libatomic1
  # Only SARA's own copy may run, or it would take the sound cards at every login.
  systemctl --global mask pipewire.socket pipewire.service wireplumber.service >/dev/null 2>&1 || true
fi
id sara-music >/dev/null 2>&1 || useradd --system --user-group --home-dir $state --no-create-home --shell /usr/sbin/nologin sara-music
install -d -m 755 $target $target/config/wireplumber/wireplumber.conf.d
install -d -m 700 -o sara-music -g sara-music $state
install -m 755 music/run.sh $target/run.sh
install -m 644 music/pipewire.conf $target/pipewire.conf
install -m 644 music/wireplumber.conf $target/config/wireplumber/wireplumber.conf.d/sara.conf
install -m 644 music/sara-music.service /etc/systemd/system/sara-music.service

work=$(mktemp -d /opt/sara/music-new.XXXX)
trap 'rm -rf "$work"' EXIT
newest=$(curl -sSfI --retry 2 --max-time 30 "$url" | tr -d '\r' | sed -n 's/^etag: *//Ip') || newest=
if [ -z "$newest" ] && [ -x $target/soloist ]; then
  echo "Spotify did not answer, so its player stays as it is."
elif [ -z "$newest" ] || [ "$newest" != "$(cat $target/build 2>/dev/null)" ] || [ ! -x $target/soloist ]; then
  # A copy of the same build that was brought over by hand saves the download. Spotify's etag is the file's MD5.
  here=../soloist_release_arm64.tar.gz
  if [ -n "$newest" ] && [ -f $here ] && [ "\"$(md5sum < $here | cut -d' ' -f1)\"" = "$newest" ]; then
    echo "Using the copy of Spotify's player in this folder"
    cp $here "$work/player.tar.gz"
  else
    echo "Downloading Spotify's player (14 MB)"
    for try in 1 2 3 4 5 6; do  # weak Wi-Fi: go on where the last try stopped
      curl -sSfL -C - --speed-limit 1000 --speed-time 20 --max-time 300 --proto =https --proto-redir =https \
        -o "$work/player.tar.gz" "$url" && break
      [ $try = 6 ] && exit 1
      echo "The connection dropped. Going on with the download."
      sleep 3
    done
  fi
  tar -xzf "$work/player.tar.gz" -C "$work" --no-same-owner soloist
  chown root:root "$work" "$work/soloist"
  chmod 755 "$work" "$work/soloist"
  HOME=$state runuser -u sara-music -- "$work/soloist" --version  # stops here if it can't run on this Pi
  mv -f "$work/soloist" $target/soloist
  echo "$newest" > $target/build
  rm -f $state/expired
fi
systemctl daemon-reload
systemctl enable sara-music.service >/dev/null 2>&1
systemctl restart sara-music.service
[ -e $state/key-saved ] || echo "To hear Spotify on SARA, save your Soloist key once: sudo ./spotify-key.sh"
