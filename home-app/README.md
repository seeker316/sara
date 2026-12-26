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
    SARA_PHONE_URL=http://<the Pi's Wi-Fi address>:8080/phone

On SARA's screen, open Status, tap "Connect a phone" and scan the code. Reserve the Pi's
Wi-Fi address in the router. Traffic is not encrypted, so never open port 8080 to the internet.
