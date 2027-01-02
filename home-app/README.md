# SARA, phase one

A touch screen for the home inventory: stock, expiry dates and a shopping list.

- `hmi/app.py`: the screen. Draws straight to the display, with no desktop needed.
- `hmi/look.py`: how it looks: colours, logo, icons. `hmi/wallpapers/`: the pictures behind the pages.
- `hmi/panel.py`: the panel and touch sensor.
- `server/sara_api.py`: the API the screen and phones use.
- `server/around.py`: the weather, the calendar and Spotify.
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

## Finding your way on the screen

**The sleep screen** is where SARA rests: the time, the weather, alerts, what is coming up, and a record
that shows what Spotify plays and turns only while it does. The sun is where it is in the sky, from the town's own sunrise to sunset, and at night
the moon takes its place, in its real phase. On the books stands chai or coffee, and after sunset other drinks too,
a new one every half hour. Tap the cat, the plant, the glass, the books, the lights, the sky or the city. Any page goes back to it after 3 minutes without a touch.

**SARA** comes when you say "Hey Sara" or swipe up. While she listens, the waves around her rise as high as
the microphone hears your voice, and lie still in silence. If she can barely hear you, she says so. Swiping up
does not open the microphone; tap Talk for that. Tap her and the pages open in a circle around her. On
every page her logo, top left, leads back to them; the moon, bottom left, goes to sleep.

You can also just chat with her, or ask about the weather, a fact or a recipe. One "Hey Sara" or
one tap on Talk starts a whole talk: after each answer she listens again for about 8 seconds. It ends when nobody
speaks, with "bas", "thank you" or "bye", or with Done. A longer answer,
such as a recipe's steps, stands in a card under her reply that scrolls; only the short reply is read out.

**People** have a first and a last name; SARA says the first one, and both when two people share it. She asks
someone without a last name herself. Whoever is deleted and comes back is asked "Are you the Raj Sharma who was
here before?". SARA answers in her own words, with moods of her own; that is part of her, not a setting.

**Planner** is a month with a coloured dot for each kind of plan: reminders, the calendar's events, planned meals and food
that expires. Tap a day to see it on the right, with what comes next below it. Tap a reminder there to finish, skip or
delete it, or a meal to open it. Add makes a reminder for the chosen day; so does saying "remind me to call mom at 6". When one is due, SARA opens it on the screen, says it, and listens for "done" or "baad mein"; the
music is silent meanwhile. An important one she asks about again until it is done. She never cuts in while someone
talks or types. Times, on that page, sets the morning summaries and the quiet hours.

**Cooking.** "What can I cook?" suggests up to three dishes from what is at home, for everyone or one person, and says
what is missing. "Check a dish" does the same for one you name. A dish has its recipe, "Buy what's missing" for the
shopping list, and "We made this", which takes what it used out of the stock after a yes. Below is the week's meal plan.
Suggestions, new dishes, new recipes and plans each take one call to the AI model; opening the pages takes none.

**Who is talking.** SARA can know people by their voice: on someone's page tap "Learn my voice" and read three
sentences. When she isn't sure, she asks, with the names as buttons. The recordings stay on the Jetson.

**Developer page.** It is hidden: tap the top right corner of the sleep screen seven times and type the
code. It holds Wi-Fi, Bluetooth, the camera board, the live log, SARA's voice, "Connect a phone", the touch
test, the town for the weather, and the state of every connection. The code is `1234` until `~/sara/.env`
has a line `SARA_DEV_PIN=<4 digits>`; change it, since 1234 is written here for all to read. Five wrong
codes make it wait 30 seconds, and it locks again when you leave or after 10 minutes. To check the code on
the backend later, change only `pin_is_right` in `hmi/app.py`.

### Weather

Developer > Weather, and type the town. SARA rounds its position to about 10 km and asks open-meteo.com
every 15 minutes. That service is free for private use only. The Jetson gets the town's name too, for when someone
asks SARA about the weather. If it is away then, or restored to defaults, the Pi sends it again.

### Calendar

"Coming up" always shows food to use within a week. To add a calendar, put its private iCal address in
`~/sara/.env` and run `update.sh`. In Google Calendar it is under the calendar's settings, "Secret address in iCal
format". Whoever has that address can read the calendar, so keep it out of chats and git.

    SARA_CALENDAR_URL=https://...

### Restore defaults
On the Developer page. It clears the people, their tastes, the stock and the lists on the Jetson, once two people have
typed the codes they each got by email. The page shows what goes and what stays. The emails and codes are never kept
on the Pi. The two addresses and the account that sends the emails are set on the Jetson: see "Restore defaults" in
the backend's README. Wi-Fi, the speaker, Spotify, the town and the wallpaper stay, because they live on the Pi.

### Spotify
SARA is a speaker in the Spotify app: play a song on a phone on the same Wi-Fi, tap the devices icon and pick SARA.
The Music page shows the song, its cover and its words, with pause, skip and volume. On the sleep screen the words
move to the top right when the cards fade away. Set it up once:

1. `sudo ./update.sh` installs Spotify's own player "Soloist" and a small sound server (PipeWire).
2. With a Spotify Premium account, make a key at https://developer.spotify.com/dashboard/soloist
3. `sudo ./spotify-key.sh` on the Pi, and paste the key. The prompt is hidden, and only the player can read the key.

- The sound comes from the Bluetooth speaker, or else from the 3.5 mm socket.
- On the sleep screen, tap the top left corner (the clock) for louder and the bottom left corner for quieter.
- The song's words come from LRCLIB (https://lrclib.net), a free database: three lines, in time with the song. It is
  sent the song's name, singer and length, and nothing else. Not every song is there.
- When you talk to SARA the music stops, and it goes on when the whole talk is over.
- A Bluetooth speaker can't play music and listen at once, so "Hey Sara" waits while music plays on it. Tap Talk
  instead, or use a USB microphone.
- Spotify's builds stop working after 90 days. `update.sh` gets the newest; the Music page says when it is needed.

`host/player.py` follows the player and passes on its sound; `host/music/` holds the service.

#### Without the key: only show what plays elsewhere

Shows the song and its cover, with pause and skip. The music itself plays wherever Spotify plays it.
Open Music on the screen, tap Connect Spotify and scan the code with a phone on the same Wi-Fi. The phone
page explains the rest: once, you make a free "app" at https://developer.spotify.com/dashboard (it needs a
Spotify Premium account) and copy its Client ID; then you sign in on Spotify's own page. SARA never sees the
password. It keeps the Client ID and one key in `data/spotify.json`, and may only see what is playing and press
play, pause and skip. For someone else's account, add them to the app under User Management first.
"Disconnect" on the Music page deletes the key; Spotify's own list of apps can take it back too.

`design/` holds the scripts that draw the scenes and the phone page's icon. `hmi/lofi.py` moves the sleep screen.

### Typing

A blinking cursor shows where the next letter goes. Tap in the words or drag along them to move it, or use the two
arrow keys beside Delete.

## Where the inventory lives

With `SARA_BACKEND_URL` and `SARA_BACKEND_TOKEN` in `~/sara/.env`, the inventory is the Jetson
backend's. The screen and phones still talk to `sara_api.py` on the Pi, and `server/jetson.py`
passes each request on, so the backend's key never reaches a phone.

| On the screen or phone | Backend |
|---|---|
| Inventory, + and − | `GET /products`, `GET /inventory`, `POST /inventory/lots`, `POST /inventory/products/{id}/use` |
| Add an item, barcodes | `GET /barcodes/{code}`, `POST /products`, `PATCH /products/{id}` |
| Shopping | `/shopping` |
| Photos and bills | `/drafts`, `GET /stores`: read, check, then confirm into stock |
| Spending (Shopping > Spending, and on a phone) | `GET /spending` |
| Exact bill (Shopping > Cheapest way to buy) | `POST /shops/{app}/bill`: fills the app's cart, orders nothing. It asks before it replaces the cart in your phone's app (Instamart) |
| Recent commands (Developer) | `GET /voice/history` |
| AI models (Developer) | `GET /models`, `GET /ai/usage?days=7`, `PUT /settings` |
| Running low (Home, and Shopping on a phone) | `GET /alerts` |
| Who uses this phone | `GET /people`, then `?person=` with each command |
| People | `/people`, `GET /predictions?person_id=` for what each person has left |
| Whose (Add an item, or tap an item in Inventory) | `owner_id` on `/inventory/lots`, `PATCH /products/{id}` with `personal` |
| SARA's voice (Developer > SARA's voice) | `GET /speech/{key}`, `GET /voices`, `POST /speak`, `PUT /settings` |
| Cheapest way to buy (Shopping) | `GET /shops/plan` and `/shops/plan/last`; Shops: `/shops`. It compares prices and never orders |
| Tastes, diets and allergies (People) | `/preferences` |
| Get to know (People): a short chat, also after "add Raj" by voice | `/people/{id}/chat`, `/chat/answer`, `/chat/stop` |
| About (People): what SARA knows, and the kept recordings of their voice | `/people/{id}/about`, `/people/{id}/voice-samples` |
| "How did you like it?" (Home, or after the first pack is finished) | `/preferences/questions` |
| Undo the last command (Talk) | `POST /voice/undo` |
| Talk | `POST /voice`, `POST /voice/{id}/confirm`, `POST /voice/{id}/cancel`; typed on a phone: `POST /voice/text` |

Inventory and Shopping can be filtered by whose and by type; Inventory also by in stock, running
low, run out and use soon. Long lists scroll with a finger. On the shared screen they go back to "All" when you leave the list.

Each item has a small picture, suggested from its name (`server/emojis.py`). A picture chosen by hand is
kept on the Pi in `data/emojis.json`. The pictures in `hmi/emoji` come from the Noto Color Emoji font.
The letters of the lyrics in `hmi/fonts` are Noto Serif (English, Hindi, Punjabi), under the licence next to them.

While a "get to know" chat is open (up to 5 minutes after the last answer), whatever anyone says to
SARA counts as that person's answer, unless it is clearly something else. Spoken answers are kept on
the Jetson, to recognise voices later; `SARA_KEEP_VOICE_SAMPLES=false` there turns that off.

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

### Groceries from a photo

On the Pi's screen: Camera (or Inventory > "Add by photo") > "Take photo" > "Add groceries" ("Only one thing" for a single item). The
photo is then sent to the backend's AI model, which may be an online service; nothing is sent before
that tap. Reading takes 10 to 60 seconds.

"Check the groceries" lists what was found. Tap a line for its name, amount, price, best-before date
and, for a personal thing, whose it is. "Not kept" counts as spending only. "Add a thing" is for
something the photo missed, and "Add the bill" takes a photo of the bill, now or later. Nothing
reaches the stock before "Put ... into stock"; unfinished lists wait under Camera > "To check".

## Phones

The Pi's `~/sara/.env` also needs these two lines. The token is required.

    SARA_TOKEN=<a long random secret>
    SARA_PHONE_URL=https://<the Pi's Wi-Fi address>:8443/phone

On SARA's screen, open the Developer page, tap "Connect a phone" and scan the code. Reserve the Pi's
Wi-Fi address in the router. The HTTPS certificate is home-made, so Chrome warns
once: tap Advanced, then Proceed. Never open ports 8080 or 8443 to the internet.

## Wi-Fi, speaker and microphone

`host/` holds a small service that runs on the Pi itself, outside Docker. The screen uses it
on the Developer page, under Wi-Fi, Bluetooth and Live log. `update.sh` installs it.

The service connects the speaker used last again by itself when it drops or was switched off: after a
few seconds, then at least once a minute. "Forget" stops that. To see when it dropped:
`journalctl -u sara-host | grep -E "Speaker|Wake|Heard"`.
Its messages: `journalctl -u sara-host -u bluealsa -f`

To change the router's Wi-Fi password without losing the camera:
1. In Developer > Wi-Fi, tap "New password", type the new one, and tap "Save on the camera".
2. Change it in the router.
3. On the same page, type it again and tap "Connect SARA".

## Camera log

`camera/logs.sh` shows the camera's log over Wi-Fi. The camera tries the saved Wi-Fi first, then
the one built in from `secrets.h`. `CAMERA_IP` in `secrets.h` gives it a fixed address.

## Android app

`android/` is the phone page as an app, with "Hey Sara" on the phone. See `android/README.md`.

## Talk

### "Hey Sara"

`host/wake.py` listens on the Pi for "Hey Sara", then the screen opens Talk and records the
command. You can say it in one breath: "Hey Sara, add two litres of milk". Until it hears its
name, no sound leaves the Pi and none is stored. Switch it off under Developer > Bluetooth.

`host/wake-install.sh` (run by `update.sh`) downloads the detector once, 51 MB, and checks every
file: sherpa-onnx 2.0.4 from pypi.org and its zh-en-3M-2025-12-20 model from github.com/k2-fsa.

Use a USB microphone. A Bluetooth speaker's works, but it misses more, and it keeps the speaker
in call mode. Similar phrases, such as "Hey Siri" or "Hey, sorry", can also open Talk. To make it
hear more or less, change `PATHS` and `SCORE` in `host/wake.py`, then run `update.sh`.

The Hindi way of saying it, "हे सारा", counts only just after a short pause, because everyday Hindi
has similar sounds. The Pi makes a quiet microphone louder for the detector. To see what it heard:

    journalctl -u sara-host | grep Heard

Talk records one command (15 seconds at most) on the screen's microphone or on a phone and sends it
through the Pi's API to the Jetson backend. The Pi's `~/sara/.env` needs:

    SARA_BACKEND_URL=http://<Jetson address>:8000
    SARA_BACKEND_TOKEN=<the backend's SARA_API_TOKEN>

The backend must answer this request within 45 seconds:

    POST /voice
    X-Sara-Token: <key>
    Content-Type: audio/wav        16-bit mono, 16000 Hz (8000 Hz from a Bluetooth
                                   speaker only after "sudo ./mic-rate.sh 8")

    200 {"text": "do litre doodh add karo", "english": "add 2 litres of milk",
         "reply": "Add 2 L of Milk? Say yes or no.", "command_id": 12, "pending": true}

`text` is what was said (empty if nothing was understood), `english` is the same in English, and
`reply` is what SARA answers. Questions are answered straight away.

A change waits for a yes: `pending` is true, and the screen and phones show "Yes, do it" and "No".
They send `POST /voice/{command_id}/confirm` or `/cancel`. Saying "yes", "haan", "no" or "cancel"
as the next command does the same. The screen and phones listen for that answer by themselves after
a spoken command. If they hear nothing, the buttons stay. The backend drops the question after 2 minutes; the buttons go after 110 seconds.

Sometimes SARA needs one more thing first: "Whose Dove Soap is it? Prateek or Raj?". The Pi's API
marks this answer `asks: true`, and the next command ("Raj's") answers it. The screen and phones
listen for it by themselves. A phone stops recording when you finish speaking.

A phone can belong to one person (Talk, "Who uses this phone?"), so "my soap" is theirs. The shared
screen doesn't guess: SARA asks. Personal items have a line for each person in the inventory. See
`docs/pi-profiles.md`.

Some questions have two useful answers: "Juice is shared by everyone. Should it be just Raj's?". Then
the backend sends `yes_means` and `no_means`, the buttons say what each one does, and a third,
"Cancel", changes nothing (`/cancel?drop=true`).

### Answers read out

The screen shows an answer first, then the Pi plays the backend's recording of it on the Bluetooth
speaker, or on the 3.5 mm socket if none is connected. Tapping Talk stops it. After "Hey Sara" the
screen reads a question to the end before it listens. Choose the voice, or switch this off, under
Developer > SARA's voice. A phone reads out only answers to spoken commands.
This needs a backend with `docs/pi-speech.md`; with an older one, answers are only shown.

Setup and checks are in `docs/pi-voice-setup.md` and `docs/pi-voice-confirm.md` at the top of the
repository.
Recordings are never written to disk on the Pi.

## Try it on a computer

    tests/local/run.sh [backend folder]     # default: ~/sara-git/backend

Opens the real backend with made-up items, the phone page and the Pi's screen (the mouse is the
finger), for this computer only. The addresses are printed; Ctrl+C stops it. Without an AI key it
understands only a few typed commands; set `GEMINI_API_KEY` for the real AI. The camera, Wi-Fi,
sound and "Hey Sara" need the Pi. To start with fresh items, delete `~/.cache/sara-local/data`.

To compare voices and photo recognition, run `tests/lab/run.sh` instead and open
http://localhost:18070. Put your own keys in `~/.config/sara-local/keys.env`;
`tests/lab/get_voices.sh` downloads the offline voices (about 270 MB). Photos and results stay in
`~/.cache/sara-local/lab`, outside the project.

## Tests

    <backend's Python> tests/test_jetson.py <backend folder>     # this API in front of the real backend
    <backend's Python> tests/test_jetson_planner.py <backend folder>     # reminders, the morning's summary, voices
    <backend's Python> tests/test_jetson_meals.py <backend folder>     # cooking and the meal plan
    <backend's Python> tests/test_jetson_drafts.py <backend folder>     # groceries from a photo, and their bill
    for part in talk pages sleep plan cook more typing trip house; do     # the screen, in nine parts that may run side by side
      docker run --rm --user $(id -u):$(id -g) -v $PWD/tests:/t:ro -v <pictures folder>:/out sara python3 /t/test_screen_$part.py
    done

    python3 tests/test_speech.py     # the Pi service reading answers out, without a speaker
    python3 tests/test_player.py     # SARA as a Spotify speaker, with a pretend player
    python3 tests/test_around.py     # weather, calendar and Spotify, with pretend services
    python3 tests/test_host.py       # the live log, the wallpaper setting and the Pi's health
    python3 tests/test_bluetooth.py  # the speaker dropping and coming back, and "Hey Sara"

`tests/phone.sh <backend folder> <pictures folder>` checks the phone page in Chrome (add `app` for the Android one). No test touches the real inventory.
