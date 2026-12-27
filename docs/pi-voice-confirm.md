# Yes / No buttons for voice commands on the Pi

When a voice command would change the stock or the shopping list, SARA now asks first and changes
nothing until the user agrees:

> **You said:** do litre doodh aaya
> **SARA:** Add 2 L of Milk? Say yes or no.

The user can already answer by voice: the next recording, "haan" or "nahi", decides. Nothing on
the Pi has to change for that. This guide adds **Yes** and **No** buttons to the Talk screen as a
second way to answer. It's three small changes, all on the `home-app` branch:

1. `server/sara_api.py`: pass two more fields from the backend's answer, and relay the button
   presses.
2. `hmi/app.py`: show the buttons while SARA is waiting, and send the press.
3. Test.

Setting up the voice relay itself (`.env`, token) is in [pi-voice-setup.md](pi-voice-setup.md).

## What the Jetson backend does

`POST /voice` (unchanged request) now answers with two more fields:

```json
{"text": "do litre doodh aaya", "reply": "Add 2 L of Milk? Say yes or no.",
 "pending": true, "command_id": 42, ...}
```

- `pending` is true when SARA is waiting for yes or no. Nothing has changed yet.
- `command_id` names the waiting command.

`pending` is false for questions ("what's on the list?"), for answers SARA can give straight away,
and for the spoken yes/no itself. When that next recording is "haan", the answer is
`{"text": "haan", "reply": "Added 2 L of Milk.", "pending": false, ...}`.

For the buttons there are two new endpoints on the backend. Both need `X-Sara-Token` and take an
empty body:

| Request | Answer |
|---|---|
| `POST /voice/{command_id}/confirm` | 200 `{"command_id": 42, "status": "done", "reply": "Added 2 L of Milk.", ...}` |
| `POST /voice/{command_id}/cancel` | 200 `{"command_id": 42, "status": "cancelled", "reply": "Cancelled, nothing changed.", ...}` |

They can also answer **409** `{"detail": "..."}` when the command no longer waits:

- "That was already done." (already answered by voice or the other button)
- "That was already cancelled." (cancelled, or a new command was given since)
- "That waited too long and was dropped. Please say it again." (after 2 minutes)

An unknown id gets **404**. A confirm takes about a second; no AI model is involved.

## 1. `server/sara_api.py`

### Pass the two fields on

In `relay_voice`, the success line returns only `text` and `reply`. Add `pending` and
`command_id`:

```python
        return {"text": str(answer.get("text") or ""), "reply": str(answer.get("reply") or ""),
                "pending": bool(answer.get("pending")), "command_id": answer.get("command_id")}
```

### Relay the button presses

Add these functions next to `relay_voice`:

```python
def decide_voice(command_id, decision):
    """Passes a Yes or No button press for a waiting voice command to the backend."""
    if not BACKEND:
        raise ApiError(503, "The Jetson backend is not set up yet.")
    request = urllib.request.Request("{}/voice/{}/{}".format(BACKEND, command_id, decision), b"", {
        "X-Sara-Token": BACKEND_TOKEN, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            answer = json.loads(response.read(100000).decode())
        return {"reply": str(answer.get("reply") or ""), "status": str(answer.get("status") or "")}
    except urllib.error.HTTPError as e:
        if e.code in (404, 409):  # no longer waiting: the backend says why
            try:
                detail = json.loads(e.read(10000).decode()).get("detail")
            except (ValueError, AttributeError):
                detail = None
            raise ApiError(409, detail or "That is no longer waiting for an answer.")
        sys.stderr.write("backend voice {}: HTTP {}\n".format(decision, e.code))
        raise ApiError(502, {401: "The Jetson backend refused SARA's key.",
                             403: "The Jetson backend refused SARA's key."}.get(
                                 e.code, "The Jetson backend could not process that. Try again."))
    except socket.timeout:
        raise ApiError(504, "The Jetson backend took too long. Try again.")
    except (OSError, ValueError, AttributeError) as e:
        sys.stderr.write("backend voice {}: {!r}\n".format(decision, e))
        raise ApiError(502, "Can't reach the Jetson backend.")


def confirm_voice(_db, _body, command_id):
    return decide_voice(command_id, "confirm")


def cancel_voice(_db, _body, command_id):
    return decide_voice(command_id, "cancel")
```

Add the routes to `ROUTES`, after `("POST", r"/voice", relay_voice)`:

```python
    ("POST", r"/voice/(\d+)/confirm", confirm_voice),
    ("POST", r"/voice/(\d+)/cancel", cancel_voice),
```

`dispatch` already turns the `(\d+)` group into an `int` and passes it as `command_id`. These
routes take an ordinary JSON body (`{}`), so the size check and JSON parsing work as they are.

Add both to `RAW`, so they don't take the Pi database's write lock (they don't touch the Pi
database):

```python
RAW = (scan_picture, relay_voice, confirm_voice, cancel_voice)
```

`RAW` is only used to choose the database transaction mode. How the body is read depends on the
path (`self.path == "/voice"`), so the new routes still get JSON.

## 2. `hmi/app.py`

### Keep the fields

`start_talk` already keeps the whole answer (`dict(answer, state="answer")`), so `pending` and
`command_id` reach `self.talk` with no change. Do add the time the question was asked, so the
buttons can disappear before the backend's 2-minute limit:

```python
                self.post({"turn": turn, "talk": dict(answer, state="answer", asked_at=time.monotonic())})
```

### Send a button press

Add these methods to `App`, next to `drop_talk`:

```python
    def decide_talk(self, decision):
        """Yes or No for the command SARA is waiting on."""
        command_id, said = self.talk.get("command_id"), self.talk.get("text", "")
        if not command_id or self.turn:
            return
        turn = self.turn = threading.Event()
        self.talk = dict(self.talk, pending=False, reply="One moment...")

        def work():
            try:
                result = call("/voice/{}/{}".format(command_id, decision), {}, timeout=25)
                self.post({"turn": turn, "talk": {"state": "answer", "text": said, "reply": result["reply"],
                                                  "pending": False}})
            except ApiError as e:
                self.post({"turn": turn, "talk": {"state": "problem", "reply": str(e)}})
            except (OSError, ValueError, KeyError):
                self.post({"turn": turn, "talk": {"state": "problem", "reply": "That did not work. Try again."}})
        threading.Thread(target=work, daemon=True).start()

    def confirm_talk(self):
        self.decide_talk("confirm")

    def cancel_talk(self):
        self.decide_talk("cancel")
```

These reuse `call()` (JSON, token, error message from `{"error": ...}`) and the existing
`turn` / `receive_talk` flow. `receive_talk` sets `self.turn = None` again and refreshes the
inventory after an `answer`, so the screen shows the change right away.

### Show the buttons

In `page_talk`, after the `elif state == "problem":` block and before the "I'm done" button,
add:

```python
        waiting = (state == "answer" and self.talk.get("pending") and self.talk.get("command_id")
                   and time.monotonic() - self.talk.get("asked_at", 0) < 110)
        if waiting:
            self.button((x, 600, 300, 96), "Yes, do it", self.confirm_talk, True, 30)
            self.button((x + w - 240, 600, 240, 96), "No", self.cancel_talk, size=28)
```

Use words rather than ✓ / ✗ unless the screen's font has those symbols. The reply already ends
with "Say yes or no.", so the buttons are an alternative to speaking, not the only way.

Starting a new Talk replaces `self.talk`, which hides the buttons. A spoken "haan" or "nahi"
comes back with `pending: false`, which hides them too.

## 3. Test

From the Pi, after restarting with `sudo docker compose up -d --build` in `home-app`:

1. Say "add bread to the shopping list". The screen shows "Add Bread to the shopping list? Say
   yes or no." with **Yes, do it** and **No**.
2. Tap **Yes, do it**. It shows "Added Bread to the shopping list."
3. Say "add jam to the shopping list" and tap **No**. It shows "Cancelled, nothing changed."
4. Say "add tea to the shopping list" and answer by voice: "haan". It shows "Added Tea to the
   shopping list." with no buttons.
5. Say "add salt to the shopping list" and wait over 2 minutes. The buttons disappear. If you
   tap one just before that, the screen says the command waited too long.
6. Ask "what's on the shopping list?". The answer comes straight away, with no buttons.

To check the relay without the screen (find the id with step 1, then):

```sh
set -a; . ./.env; set +a
curl -s -X POST -H "X-Sara-Token: $SARA_TOKEN" -H "Content-Type: application/json" -d '{}' \
     http://localhost:8080/voice/<command_id>/confirm
```

Note that this uses the Pi's own `SARA_TOKEN`, because it talks to the Pi's API. The Pi then
uses `SARA_BACKEND_TOKEN` towards the Jetson.

If something fails, send Prateek the HTTP code and the time, so he can check the Jetson's logs.
