# SARA, phase one

A touch screen for the home inventory: stock, expiry dates and a shopping list.

- `hmi/app.py`: the screen. Draws straight to the display, with no desktop needed.
- `hmi/panel.py`: the panel and touch sensor.
- `server/sara_api.py`: the API the screen and phones use.
- `server/jetson.py`: the inventory on the Jetson backend. `server/common.py`: shared checks.
- `docker-compose.yml`: runs both on the Raspberry Pi and restarts them at boot.

- `camera/sara_cam`: software for the ESP32-CAM. `secrets.h` in there holds the Wi-Fi
  password and the camera's key; keep it private.

Scanning a new barcode looks its name up at openfoodfacts.org. Only the barcode number is sent.
Photos and bills go to the AI model chosen on the backend, which may be an online service.

## Install on the Pi

    cd ~/sara && sudo ./install.sh

## Everyday commands (on the Pi, in `~/sara`)

    sudo docker-compose logs -f hmi       # see what the screen is doing
    sudo docker-compose stop hmi          # back to the text login
    sudo docker-compose up -d --build     # apply code changes

## Where the inventory lives

With `SARA_BACKEND_URL` and `SARA_BACKEND_TOKEN` in `~/sara/.env`, the inventory is the Jetson
backend's. The screen and phones still talk to `sara_api.py` on the Pi, and `server/jetson.py`
passes each request on, so the backend's key never reaches a phone.

| On the screen or phone | Backend |
|---|---|
| Inventory, + and − | `GET /products`, `GET /inventory`, `POST /inventory/lots`, `POST /inventory/products/{id}/use` |
| Add an item, barcodes | `GET /barcodes/{code}`, `POST /products`, `PATCH /products/{id}` |
| Shopping | `/shopping` |
| Photos and bills (phone) | `/drafts`: read, check, then confirm into stock |
| Spending (phone) | `GET /spending` |
| Talk | `POST /voice`, `POST /voice/{id}/confirm`, `POST /voice/{id}/cancel`; typed on a phone: `POST /voice/text` |

The backend counts in g, ml and pcs; amounts of 1000 or more are shown in kg and L. It keeps one
barcode for each item, so a second brand needs its own name, such as "Amul milk". If the Jetson
is off, changes are refused, not saved on the Pi for later.

Without `SARA_BACKEND_URL`, the Pi keeps its own inventory in `data/sara.db`, and photos, bills
and spending are off. The two are never mixed or copied.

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

### "Hey Sara"

`host/wake.py` listens on the Pi for "Hey Sara", then the screen opens Talk and records the
command. You can say it in one breath: "Hey Sara, add two litres of milk". Until it hears its
name, no sound leaves the Pi and none is stored. Switch it off under Status, "Speaker and mic".

`host/wake-install.sh` (run by `update.sh`) downloads the detector once, 51 MB, and checks every
file: sherpa-onnx 2.0.4 from pypi.org and its zh-en-3M-2025-12-20 model from github.com/k2-fsa.

Use a USB microphone. A Bluetooth speaker's works, but it misses more, and it keeps the speaker
in call mode. Similar phrases, such as "Hey Siri" or "Hey, sorry", can also open Talk. To make it
hear more or less, change `PATHS` and `SCORE` in `host/wake.py`, then run `update.sh`.

Talk records one command (15 seconds at most) on the screen's microphone or on a phone and sends it
through the Pi's API to the Jetson backend. The Pi's `~/sara/.env` needs:

    SARA_BACKEND_URL=http://<Jetson address>:8000
    SARA_BACKEND_TOKEN=<the backend's SARA_API_TOKEN>

The backend must answer this request within 45 seconds:

    POST /voice
    X-Sara-Token: <key>
    Content-Type: audio/wav        16-bit mono; 16000 Hz from phones and USB microphones,
                                   8000 Hz from a Bluetooth speaker

    200 {"text": "do litre doodh add karo", "english": "add 2 litres of milk",
         "reply": "Add 2 L of Milk? Say yes or no.", "command_id": 12, "pending": true}

`text` is what was said (empty if nothing was understood), `english` is the same in English, and
`reply` is what SARA answers. Questions are answered straight away.

A change waits for a yes: `pending` is true, and the screen and phones show "Yes, do it" and "No".
They send `POST /voice/{command_id}/confirm` or `/cancel`. Saying "yes", "haan", "no" or "cancel"
as the next command does the same. After "Hey Sara", the screen listens for that answer by itself,
once. The backend drops the question after 2 minutes; the buttons go after 110 seconds.

Setup and checks are in `docs/pi-voice-setup.md` and `docs/pi-voice-confirm.md` at the top of the
repository.
Recordings are never written to disk on the Pi.
