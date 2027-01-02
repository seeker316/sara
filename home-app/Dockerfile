# One image for both the screen and the temporary inventory API.
FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-pygame fonts-lato \
      libgbm1 libegl1 libgles2 libgl1-mesa-dri libudev1 \
 && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends python3-zbar python3-segno ca-certificates \
      fonts-lohit-deva fonts-lohit-guru \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/sara_api.py server/jetson.py server/common.py server/emojis.py server/around.py server/voice_music.p[y] server/phone.html server/spotify.html server/icon.png server/manifest.json hmi/app.py hmi/look.py hmi/lofi.py hmi/panel.py ./
COPY hmi/emoji/*.png emoji/
COPY hmi/fonts/*.ttf fonts/
COPY hmi/wallpapers/*.png wallpapers/
ENV PYTHONUNBUFFERED=1
