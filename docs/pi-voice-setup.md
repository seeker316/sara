# Connecting the Pi touch screen to SARA's voice endpoint

The touch screen's Talk feature (the `home-app` branch, `relay_voice` in `sara_api.py`) sends
each recording to the SARA backend on the Jetson, which returns the spoken text. The backend side
is deployed and working. These steps set up and check the Pi side.

## What the backend expects

- `POST http://192.168.1.8:8000/voice`
- Header `X-Sara-Token: <token>`, and `Content-Type: audio/wav`
- Body: the raw recording, 16-bit mono WAV at 16000 Hz or 8000 Hz, at most 30 s (the HMI's own
  limit of 15 s is fine)
- Answer (200): `{"text": "do litre doodh aaya", "reply": "Add 2 L of Milk? Say yes or no.", ...}`
  - `text` is what was said. Hindi is written in English letters. It is empty for silence or if
    nothing was understood.
  - `reply` is what SARA asks, did or answers ("Add 2 L of Milk? Say yes or no.", "Added 2 L of
    Milk.", "Shopping list: bread, eggs.", "How much ghee did you buy?"). Show it under `text`.
  - Changes wait for a yes. The user can answer by voice ("haan" or "nahi") with no Pi change.
    For ✓/✗ buttons on the screen, see [pi-voice-confirm.md](pi-voice-confirm.md).
  - Extra fields (`english`, `language`, `actions`, `pending`, `command_id`, ...) can be ignored
    until then.
- It usually answers in 3 to 5 seconds (hearing, then working out the command). A spoken yes or
  no takes about 2 seconds.

## 1. Set the Pi's `.env`

Docker Compose reads the `.env` next to `home-app/docker-compose.yml` and passes the values to
the `api` container. That `.env` needs:

```
SARA_BACKEND_URL=http://192.168.1.8:8000
SARA_BACKEND_TOKEN=<the Jetson's token>
```

Prateek will give you the token value privately. Never commit it or post it in chat.

- **This is not `SARA_TOKEN`.** `SARA_TOKEN` is the Pi's own key, used between the screen and
  the Pi's API. `SARA_BACKEND_TOKEN` is a different value: the Jetson's key.
- Paste only the value, with **no quotes** and **no spaces** around it.
- It is **43 characters** long.
- Make sure there is no Windows line ending. If the file was edited on Windows, run
  `sed -i 's/\r$//' .env`.

Then recreate the containers so they get the new values. In the `home-app` folder, run
`sudo docker compose up -d` (or `./update.sh`). **`docker compose restart` is not enough**: it
keeps the old values.

## 2. Check the token matches

Check the value the running `api` container really has, not just the file. In the `home-app`
folder, run this. It prints a fingerprint, not the token itself:

```sh
sudo docker compose exec api python3 -c "import os,hashlib; v=os.environ.get('SARA_BACKEND_TOKEN',''); print(hashlib.sha256(v.encode()).hexdigest()[:12], 'length', len(v))"
```

(Use `docker-compose` instead of `docker compose` if that's the one installed.)

It must print **`ed60c6b3d753 length 43`**.

- **`length 0`**: the container didn't get the value. Check the variable name in `.env`, then run
  `docker compose up -d` again.
- **A different fingerprint**: the value is wrong. Usually that's the Pi's `SARA_TOKEN` pasted by
  mistake, quotes, a stray space, or a cut-off paste.

## 3. Check the Jetson is reachable

```sh
curl http://192.168.1.8:8000/health
```

The answer should be `{"status":"ok","version":"0.1.0"}`.

Then check the token and audio path from the Pi. This records 3 seconds from the default mic and
sends it:

```sh
set -a; . ./.env; set +a
arecord -q -d 3 -f S16_LE -r 16000 -c 1 /tmp/test.wav
curl -s -w "\nHTTP %{http_code}\n" -H "X-Sara-Token: $SARA_BACKEND_TOKEN" \
     -H "Content-Type: audio/wav" --data-binary @/tmp/test.wav "$SARA_BACKEND_URL/voice"
```

Say something while it records. You should get `HTTP 200` and your words in `text`.

## 4. Test from the touch screen

Try these and note what the screen shows:

1. A plain English sentence, e.g. "add two litres of milk"
2. A Hindi or Hinglish sentence
3. A product or store name you use
4. A few seconds of silence. This should come back empty, which the screen shows as a problem;
   that is expected.

## If something goes wrong

| What you see | HTTP code | Cause and fix |
|---|---|---|
| "refused SARA's key" | 401 / 403 | Token mismatch. Fix `.env`, run `docker compose up -d`, and redo step 2. |
| "can't understand speech yet" | 404 / 405 | `SARA_BACKEND_URL` is wrong (it should have no trailing `/voice`), or it points at something other than the Jetson. |
| Can't connect / timeout | none | The Pi can't reach `192.168.1.8:8000`. Check step 3 and that both are on the home network. |
| Error about the recording | 422 | The audio isn't a valid recording, or is longer than 30 s. Check the mic is sending real 16-bit mono WAV. |
| Error, recording too big | 413 | The body is over 10 MB. That shouldn't happen with normal recordings. |
| Empty text while you were talking | 200 | The mic is too quiet or not the one being recorded. Check `arecord -l` and the input level (`alsamixer`). |

If it still fails, send Prateek the HTTP code and the time you tried, and he can check the
backend logs on the Jetson.
