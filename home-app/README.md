# SARA, phase one

A touch screen for the home inventory: stock, expiry dates and a shopping list.

- `hmi/app.py`: the screen. Draws straight to the display, with no desktop needed.
- `hmi/panel.py`: the panel and touch sensor.
- `server/sara_api.py`: the inventory API and its SQLite database (`data/sara.db`).
- `docker-compose.yml`: runs both on the Raspberry Pi and restarts them at boot.

- `camera/sara_cam`: software for the ESP32-CAM. `secrets.h` in there holds the Wi-Fi
  password and the camera's key; keep it private.

Scanning a new barcode looks its name up at openfoodfacts.org. Only the barcode number is sent.

## Install on the Pi

    cd ~/sara && sudo ./install.sh

## Everyday commands (on the Pi, in `~/sara`)

    sudo docker-compose logs -f hmi       # see what the screen is doing
    sudo docker-compose stop hmi          # back to the text login
    sudo docker-compose up -d --build     # apply code changes

## Move the database to the Jetson

1. On the Pi: `sudo docker-compose stop`, then copy the whole `data` folder and
   `server/sara_api.py` to the Jetson.
2. On the Jetson (Python 3.6 or newer, nothing to install):
   `SARA_DB=data/sara.db SARA_TOKEN=<secret> python3 sara_api.py`
3. On the Pi, create `~/sara/.env`:

       SARA_API_URL=http://<jetson address>:8080
       SARA_TOKEN=<the same secret>

4. `sudo docker-compose up -d --no-deps hmi`

Without a token, anyone on the home network can change the inventory. Traffic is
not encrypted, so never open this port to the internet.

## Camera

The Pi's `~/sara/.env` needs the camera's address and its key from `secrets.h`:

    SARA_CAM_URL=http://<camera address>
    SARA_CAM_TOKEN=<CAMERA_TOKEN>

Reserve the camera's address in the router, or it can change after a power cut.

To change the camera software later, edit `camera/sara_cam/sara_cam.ino` and run
`camera/update-wifi.sh` on the laptop. No wires are needed.

## Phones

The Pi's `~/sara/.env` also needs these two lines. The token is required.

    SARA_TOKEN=<a long random secret>
    SARA_PHONE_URL=https://<the Pi's Wi-Fi address>:8443/phone

On SARA's screen, open Status, tap "Connect a phone" and scan the code. Reserve the Pi's
Wi-Fi address in the router. The HTTPS certificate is home-made, so Chrome warns
once: tap Advanced, then Proceed. Never open ports 8080 or 8443 to the internet.

## Wi-Fi, speaker and microphone

`host/` holds a small service that runs on the Pi itself, outside Docker. The screen uses it
under Status > Wi-Fi and Status > Speaker and mic. `update.sh` installs it.
Its messages: `journalctl -u sara-host -u bluealsa -f`

To change the router's Wi-Fi password without losing the camera:
1. In Status > Wi-Fi, tap "New password", type the new one, and tap "Save on the camera".
2. Change it in the router.
3. On the same page, type it again and tap "Connect SARA".

## Camera log

`camera/logs.sh` shows the camera's log over Wi-Fi. The camera tries the saved Wi-Fi first, then
the one built in from `secrets.h`. `CAMERA_IP` in `secrets.h` gives it a fixed address.

## Talk

Talk records one command (15 seconds at most) on the screen's microphone or on a phone and sends it
through the Pi's API to the Jetson backend. The Pi's `~/sara/.env` needs:

    SARA_BACKEND_URL=http://<Jetson address>:8000
    SARA_BACKEND_TOKEN=<the backend's SARA_API_TOKEN>

The backend must answer this request within 45 seconds:

    POST /voice
    X-Sara-Token: <key>
    Content-Type: audio/wav        16-bit mono; 16000 Hz from phones and USB microphones,
                                   8000 Hz from a Bluetooth speaker

    200 {"text": "add two litres of milk", "reply": "Added 2 L of milk."}

`text` is what was said (empty if nothing was understood). `reply` is what SARA shows.
Recordings are never written to disk on the Pi.
