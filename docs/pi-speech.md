# Playing SARA's spoken replies on the Pi

SARA can now say its replies out loud. The Jetson makes the audio, and the Pi only fetches a
WAV file and plays it. Nothing new needs installing on the Pi to fetch it, and nothing on the
Pi has to change for text replies to keep working.

## How it works

1. The Pi sends a command as before: `POST /voice` (a recording) or `POST /voice/text`.
2. The answer has a new field, `speech_url`, for example `"/speech/3f9c0a...e1"`. It is `null`
   when there is nothing to say.
3. Show `text` and `reply` straight away, as now.
4. Then `GET http://192.168.1.8:8000<speech_url>`, with the same `X-Sara-Token` header, and
   play the WAV it returns.

The Jetson starts making the audio as soon as the reply is ready. By the time the Pi asks, it
is usually done. A short reply takes about 1 second to make, and a long one about 3 seconds.
If it isn't ready, the GET simply waits for it.

The ✓/✗ answers (`POST /voice/{id}/confirm` and `/cancel`) also have a `speech_url`, so
"Added 2 L of Milk." can be spoken too.

**Hindi.** When someone speaks Hindi or Hinglish, the reply is *spoken* in Hindi by the Hindi
voice: "2 लीटर दूध जोड़ दें? हाँ या ना कहें।". The `reply` text on the screen stays in English.
The answer's `language` field says what was spoken (`"en"`, `"hi"`, `"hi-en"`). Nothing changes
on the Pi: play `speech_url` as usual. A Hindi reply takes about a second longer to be ready.

## The audio

- Format: WAV, 16-bit mono. Piper voices are 22050 Hz.
- Response headers worth knowing about (all optional):
  - `X-Sara-Seconds`: how long it plays.
  - `X-Sara-Voice`: which voice spoke.
  - `X-Sara-Cached`: `true` when it was already made.
- Errors:
  - 404: the recording is unknown, or too old and cleared.
  - 503: the voice can't speak, for example a missing voice file. The body says why.

  In either case, just don't play anything. The text is already on the screen.

## Playing it

There are two ways to play it. Use whichever fits the app.

**From the Pi's server** (`home-app/server`), which already relays to the Jetson with the
token. Fetch the WAV there and play it on the Pi's speaker:

```python
import subprocess, tempfile, httpx

def say(speech_url: str) -> None:
    if not speech_url:
        return
    wav = httpx.get(f"{JETSON}{speech_url}", headers={"X-Sara-Token": TOKEN}, timeout=30).content
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        f.write(wav)
        f.flush()
        subprocess.run(["aplay", "-q", f.name], check=False)  # aplay comes with Raspberry Pi OS
```

If the app runs in Docker, the container needs the sound device (`devices: ["/dev/snd"]`),
or play it from the host instead.

**From the screen's browser page.** Add a relay route on the Pi's server, for example
`GET /api/speech/<key>`, that fetches `/speech/<key>` from the Jetson with the token and
returns the bytes as `audio/wav`. Then the page can do:

```js
if (answer.speech_url) new Audio("/api" + answer.speech_url).play();
```

The token must stay on the Pi's server. Never put it in the page.

Stop the audio when the user taps Talk again. Otherwise SARA talks over the next recording.

## Other things the screen can use

| Request | What it does |
|---|---|
| `POST /speak` with `{"text": "Good morning"}` | Speaks any text and returns the WAV (at most 1000 characters). Add `"voice": "sara-hindi"` to use a specific voice. |
| `GET /voices` | The voices: `id`, `language`, `description`, `in_use`, `ready`, and `problem` (why one can't speak). |
| `GET /settings` | What is in use now: `voice`, `command_model`, `speech_model`, `photo_model`. Each has `value`, `source` (`set`, `env` or `default`) and `options`. |
| `PUT /settings` with `{"voice": "sara-hindi"}` | Switches the voice from now on. `{"voice": null}` puts back the usual one. The same works for the three models. A wrong id answers 422. |

The voice can also be switched by voice ("switch to the Hindi voice", "talk in English
again"), and "undo" switches it back. A settings screen only needs `GET /settings` to show the
choices and `PUT /settings` to change one.

## Checking it from the Pi

```sh
TOKEN=...   # SARA_BACKEND_TOKEN from the Pi's .env
curl -s -H "X-Sara-Token: $TOKEN" -H "Content-Type: application/json" \
     -d '{"text": "what is on the shopping list"}' http://192.168.1.8:8000/voice/text
# copy speech_url from the answer, then:
curl -s -H "X-Sara-Token: $TOKEN" http://192.168.1.8:8000/speech/<key> -o reply.wav && aplay reply.wav
```
