# One image for both the screen and the temporary inventory API.
FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-pygame fonts-lato \
      libgbm1 libegl1 libgles2 libgl1-mesa-dri libudev1 \
 && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends python3-zbar python3-segno ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/sara_api.py server/jetson.py server/common.py server/phone.html server/icon.png server/manifest.json hmi/app.py hmi/panel.py ./
ENV PYTHONUNBUFFERED=1
