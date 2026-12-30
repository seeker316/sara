# People, personal items and "running low" on the Pi

The Jetson backend can now tell when things will run out. It also keeps **personal** items (soap,
shampoo) per person, so later the right person can be told that their soap is running out. All of
this can be set by voice, and nothing on the Pi has to change for it to work. This guide covers
two optional changes on the `home-app` branch:

1. Tell the backend **who is speaking**, when the Pi knows (for example, a phone that belongs to one
   person).
2. Show what is **running low** on the screen.

## What already works with no change

- **New voice commands.** These all go through `POST /voice` and `/voice/text` as before:
  - "add Raj" adds a person.
  - "soap is personal" makes soap a personal item; "toothpaste is shared" makes it shared again.
  - "we drink 1 litre of milk a day" and "a soap lasts me 3 weeks" tell SARA how fast things are used.
  - "tell me 5 days before the rice runs out" sets the warning time.
  - "what's running low?" lists what will run out soon.
  - "how much milk is left?" now also says how many days it lasts.
- **Follow-up questions.** When it isn't clear whose something is, the reply is a question such as
  "Whose Dove Soap is it? Prateek or Raj?". This reply has `pending: false` and no Yes/No buttons.
  The user answers with the next recording ("Raj's", "mera"), and SARA then asks the usual
  "...? Say yes or no.".
- **`GET /inventory` still answers the same fields,** plus two new ones that `list_items` can ignore:
  - `personal`: true or false.
  - `owners`: each person's stock, for example
    `[{"owner_id": 1, "owner": "Prateek", "remaining": 2, "remaining_display": "2 pcs"}]`.

  The total in `remaining` still covers everyone's stock.

## 1. Who is speaking (optional)

Without this, SARA only knows whose soap it is when someone says so ("Raj's soap", "for Raj").
With it, "my soap" works too. Send the person's name (or their id from `GET /people`) as
`?person=` on `/voice` and `/voice/text`. The `X-Sara-Person` header works as well. The name must
already exist on the backend: add it once by saying "add Raj Sharma", or with `POST /people`. A
first name works when only one person has it; with two Rajs, send the id or the full name (just
"Raj" gets **409** "Which Raj: Raj Kumar or Raj Sharma?"). The id is safest.

In `server/jetson.py`, `typed_command`:

```python
def typed_command(body):
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        raise ApiError(400, "Type a command of up to 300 characters")
    person = body.get("person")
    path = "/voice/text" + ("?person=" + urllib.parse.quote(person) if isinstance(person, str) and person else "")
    return heard(ask("POST", path, {"text": text.strip()}, 45))
```

In `server/sara_api.py`, `relay_voice` posts the raw recording to `BACKEND + "/voice"`. It has no
JSON body to carry the name, so take the name from the Pi request's own query string and add
`?person=<name>` to that URL the same way.

Where the name comes from is up to you. Two options:
- A setting per phone. Each phone sends its owner's name.
- A "Who's talking?" choice on the Talk screen. Leave it empty when nobody picks one.

An unknown name gets **404** `{"detail": "No person 'X'; add them with POST /people"}`. `ask()`
already passes that message on.

## 2. Running low (optional)

`GET /alerts` lists what is low or out, most urgent first:

```json
[{"name": "Milk", "owner": null, "status": "low", "days_left": 1.8, "runs_out_on": "2026-12-29",
  "message": "Milk: about 2 days left", "on_shopping_list": false,
  "where_to_buy": "Milk: cheapest at Blinkit, ₹56/L", "cheapest_store": "Blinkit", ...},
 {"name": "Soap", "owner": "Raj", "status": "out", "message": "Raj's Dove Soap has run out", ...}]
```

- `status` is one of these:
  - `low`: within the product's warning time, 3 days unless set otherwise.
  - `out`.
- `message` is ready to show as it is.
- `owner` is set for personal items. That is the person to tell later.
- `?person_id=<id>` gives one person's view: shared items, plus only that person's own personal items.

`GET /predictions` returns every product, with status `ok`, `low`, `out` or `unknown` (not
enough history yet). It's useful for a detail screen.

A small "Running low" box on the home screen could show the `message` lines, refreshed when
the inventory refreshes. Add `/alerts` to `jetson.ROUTES` the same way as the other `GET`
relays.

## Test

From the Talk screen:

1. Say "add Raj" and then "add Prateek", answering "haan" each time.
2. Say "soap is personal", then "haan".
3. Say "I bought a Dove soap". SARA asks "Whose Dove Soap is it? Prateek or Raj?". Say "Raj's",
   then "haan". The reply is "Added 1 pcs of Dove Soap for Raj."
4. Say "a soap lasts Raj 3 weeks", then "haan".
5. Say "how much soap is left?". The reply is "Dove Soap: Raj 1 pcs (enough for about 3 weeks)."
6. Say "what's running low?".

If something fails, send Prateek the HTTP code and the time, so he can check the Jetson's logs.
