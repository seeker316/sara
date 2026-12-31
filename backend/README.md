# SARA backend

FastAPI service on the Jetson: grocery intake from photos, bills and the pantry camera, inventory
with expiry dates, a shopping list, spending and where-to-buy, and (later) run-out prediction. The Pi touch screen and
phones are clients of this API.

## Run on the PC

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs to try every endpoint from the browser.
Data goes to `backend/data/` (set `SARA_DATA_DIR` to change it). That folder is not committed.

## What the API offers

| Area | Endpoints |
|---|---|
| Intake | `POST /drafts` (photos and/or bills -> draft), `POST /drafts/{id}/bill`, `GET/PATCH /drafts/{id}`, item edits, `POST /drafts/{id}/confirm` |
| Spending | `GET /purchases`, `POST /purchases` (typed in, no bill), `GET /spending?period=month` |
| Prices | `GET /products/{id}/where-to-buy`, `GET /products/{id}/prices`, `POST /prices` (a price seen, not bought) |
| Camera | `GET /camera/photo`, `GET /camera/stream`, `POST /camera/scan`, `POST /camera/draft`, `POST /camera/light` |
| Stock | `GET /inventory`, `GET /inventory/expiring`, `POST /inventory/products/{id}/use`, `/inventory/lots/...` |
| Prediction | `GET /predictions`, `GET /alerts`, `GET/PUT /routines`, `DELETE /routines/{id}` |
| Lists | `GET/POST /shopping`, `POST /shopping/{id}/done` |
| Buying | `POST /shops/plan` (cheapest way to buy the list), `GET /shops/plan/last` (why each pick), `GET /shops`, `PUT /shops/{id}` (on/off), `GET /shops/{id}/search`, `POST /shops/{id}/bill`, `PUT /shops/{id}/choices` |
| Tastes | `GET/POST /preferences` (`?include_learned=true`), `DELETE /preferences/{id}`, `/preferences/rules`, `/preferences/qualities`, `/preferences/styles`, `GET /preferences/questions`, `GET /preferences/summary`; `GET /reviews`, `POST /reviews/lookup` |
| Catalog | `/products`, `GET /barcodes/{code}`, `POST /barcodes/scan`, `/people`, `/stores` |
| Voice | `POST /voice` (a recording -> what was said and what SARA did), `POST /voice/text`, `POST /voice/{id}/confirm` and `/cancel`, `POST /voice/undo`, `GET /voice/history` |
| AI | `GET /models`, `POST /ai/extract` (raw model output, for comparing models), `GET /ai/usage?days=7` (calls, tokens, cost) |
| Home | `GET/PUT /home` (the city used for the weather) |
| Voices | `GET/POST /people/{id}/voice` (learn my voice); `speaker` on `/voice` answers |
| Meals | `GET /meals/ideas`, `POST /meals/check`, `GET /meals/recipe`, `POST /meals/cooked`, `GET/POST /meals/plan`, `PATCH/DELETE /meals/plan/{id}`, `POST /meals/plan/shopping` |
| Planner | `GET/POST /reminders`, `PATCH/DELETE /reminders/{id}`, `GET /announcements`, `POST /announcements/{id}/said`; `PATCH /people/{id}` `morning_at`; `PUT /home` `summary_at`, `quiet_from`, `quiet_until` |
| Reset | `GET /reset`, `POST /reset/start`, `POST /reset/{id}/confirm` (restore defaults, approved by two emailed codes) |

With `SARA_API_TOKEN` set, every endpoint except `/health` needs the header `X-Sara-Token`.
Confirmed drafts also go to the training archive (`data/dataset/`); export it with
`python -m app.dataset.export dataset.jsonl`. A personal product on a draft (the item's
`personal` is true) goes to the item's `owner_id` when it's set, otherwise to whoever shopped
(the draft's `person_id`). Shared products belong to nobody.

## Bills

A bill can be a receipt photo, a screenshot of an app order, or a PDF invoice; send it in the
`bills` field of `POST /drafts` (with or without grocery photos), or add it later with
`POST /drafts/{id}/bill`. PDFs are always read as bills, and a photo the model recognises as a
bill is moved to the bill reader. PDF pages are rendered on this machine (pypdfium2); the PDF's
own text goes to the model with them. Several photos of one long receipt are read as one bill.

The draft's `bill.check` says whether the lines, discount, tax and charges add up to the printed
total (it updates as lines are fixed). Bill lines are matched to the photo items: the bill gives
prices and exact quantities, the photos give brands and sizes. Confirming records a purchase:
bill-level discounts are shared over the lines, so each line's price per kg, litre or piece is
what it really cost. Delivery and handling fees stay on the purchase. The store and the way the
bill prints each product are remembered for the next bill. Bills go into the training archive
too unless `SARA_ARCHIVE_BILLS=false` (bills can show a name or phone number).

## Voice

The touch screen sends what was said to `POST /voice`: the raw recording as the request body
(`Content-Type: audio/wav`, 16-bit mono, 8 or 16 kHz; MP3, OGG, FLAC and WebM work too), at
most `SARA_VOICE_MAX_SECONDS` long. SARA writes down what was said, does what it asks, and
answers `{"text": ..., "reply": ...}`, e.g. `"do litre doodh aaya"` and `"Added 2 L of Milk."`.

- **Hearing.** `text` is what was said, with Hindi written in English letters; `english` is the
  same in plain English. A silent or very short recording returns empty `text` without asking a
  model. Your product, brand and store names are given to the model so it spells them right.
  The speech model is `?model=`, else `SARA_SPEECH_MODEL`, else the default; Gemini hears audio
  directly, and an `openai_transcribe` entry in models.yaml uses a Whisper-style service.
- **Acting.** A second, text-only call (`SARA_COMMAND_MODEL`, else the default) turns the words
  into actions, given what is in stock, the other known products and the shopping list. SARA
  checks each action and carries it out itself:
  - stock: bought ("2 packs of Maggi aaye"), used, how much is left ("half the toothpaste is
    left"), finished (it then goes on the shopping list);
  - the shopping list: add, take off;
  - questions: what's in stock, how much of something (and how many days it lasts), the
    shopping list, what expires soon, what is running low;
  - how fast things go ("we drink 1 litre of milk a day", "a soap lasts me 3 weeks"), personal
    or shared ("soap is personal"), when to warn ("tell me 5 days before the rice runs out"),
    and people ("add Raj");
  - undo ("undo", "cancel that"): puts back exactly what the last command changed, unless that
    stock changed since.

  When something is missing ("How much ghee did you buy?") or unknown, `reply` asks instead of
  guessing. An unknown product that was bought is created; "one bottle of milk is 1 litre" gives
  a product counted in pieces its size (its stock is converted). `actions` lists what was done.
- **Confirming.** Anything that would change stock or the shopping list waits for a yes: the
  reply asks "Add 2 L of Milk? Say yes or no.", `pending` is true and nothing is saved yet. The
  next "yes / haan / theek hai" or "no / nahi / cancel" decides (short answers are recognised
  without a model), as do `POST /voice/{command_id}/confirm` and `/cancel` for on-screen
  buttons. Saying something else instead drops the waiting command, and so does waiting
  longer than `SARA_VOICE_CONFIRM_SECONDS` (120). Questions answer straight away.
  `SARA_VOICE_CONFIRM=false` acts without asking.
- **Asking only when it matters.** "It's finished" ends one piece or pack, not everything
  bought together. When it runs out about when SARA expected (from its routine and history),
  it is saved without asking. When it is much sooner than usual, SARA says so first: "Just
  checking: one Dove Soap usually lasts Raj about 4 weeks, but this one was bought 10 days
  ago. Mark Raj's current Dove Soap as finished? Say yes or no." That check is asked even with
  `SARA_VOICE_CONFIRM=false`. Without a usual rate yet, the ordinary yes/no applies.
- **Other endpoints.** `POST /voice/text` takes a typed command (`{"text": "used 3 eggs"}`) and
  answers the same way (confirming included). `POST /voice/undo` undoes the last change. `GET /voice/history` lists
  recent commands with what was understood and done. `POST /voice?act=false` only transcribes.

Recordings are not stored. The command log keeps the words and actions, so a local phrase
dictionary or a local model can be built from real commands later.

```sh
curl -H "X-Sara-Token: $SARA_API_TOKEN" -H "Content-Type: audio/wav" \
     --data-binary @hello.wav http://<jetson>:8000/voice
curl -H "X-Sara-Token: $SARA_API_TOKEN" -H "Content-Type: application/json" \
     -d '{"text": "what is on the shopping list"}' http://<jetson>:8000/voice/text
```

## Prediction and profiles

SARA works out when each thing runs out, without writing anything in the background:

- **Rate.** A routine that was told (by voice, or `PUT /routines` with an amount, unit and
  `every_days`) blended with the rate learned from the stock itself: how much was used, from the
  purchases and every "used", "half left" and "finished", over the time it took. With little
  history the routine counts most; each pack used shifts the weight to what was learned.
- **Today.** The last confirmed amount minus the rate times the days since. `GET /predictions`
  gives that, the days left and the run-out date for each product, with a status: `ok`, `low`
  (within its warning time: the product's `lead_days`, else `SARA_ALERT_DAYS`, 3), `out`, or
  `unknown` (no rate yet). `GET /alerts` lists what is low or out, most urgent first, with the
  cheapest store from your own purchases.
- **Personal products.** A product marked `personal` (soap, shampoo) has stock per person: each
  lot has an `owner_id`, the person who uses it, not necessarily who bought it. Predictions,
  routines and alerts are then per person, so the right person can be told later.
  `GET /inventory` lists each person's stock under `owners`; `?person_id=` on `/predictions`
  and `/alerts` shows shared products and that person's own.
- **Who is speaking.** Send the `X-Sara-Person` header (or `?person=`), a person's name or id,
  with `/voice` and `/voice/text`, e.g. from a phone that belongs to one person. Then "my soap"
  is theirs. When it isn't clear whose something is, SARA asks ("Whose Dove Soap is it?") and
  the next answer ("Raj's", "mera") finishes the request.
- **"For me" on something shared.** "Add a juice for me" when juice is shared (or new) asks
  "Juice is shared by everyone. Should it be just yours?": yes makes it personal and yours, no
  adds it to the shared stock, "cancel" drops it. The reply's `yes_means` and `no_means` say what
  the HMI's ✓ and ✗ do (`POST /voice/{id}/cancel?drop=true` cancels).
- **The shopping list** is one list; each entry can be for someone (`for_id`, "Juice (for
  Prateek)", shown in `label`). A personal product can be on it once per person, and buying
  someone's ticks off only their entry.
- **People** have a first and a last name (`POST /people` with `first_name` and `last_name`, or
  `name: "Raj Sharma"`; one name alone is refused), so two Rajs aren't mixed up. "add Raj" by
  voice asks "What's Raj's last name?" first. SARA calls people by their first name, or the full
  name when two share it; "Raj's soap" with two Rajs asks "Which Raj: Raj Kumar or Raj Sharma?".
  People added before last names were asked get asked for theirs (about once a day, after a
  command of theirs) until they answer.
- **People** can be renamed (`PATCH /people/{id}`) and deleted (`DELETE /people/{id}`,
  `?give_to=` hands their stock to someone else). These should need a login later.
- **SARA remembers deleted people.** Their tastes, rules, routines and chats go, but her bond
  with them, what she learnt about them and their voice recordings are kept (`remembered` in the
  answer). When a new profile has the same full name, she asks "Are you the Raj Sharma who was
  here before?" (in their getting-to-know chat, or after their next command): yes brings it all
  back and she says she remembers them; no starts fresh. With voice recognition (later) their
  voice will have to match too. Undoing "add Raj" after that keeps remembering them.

The HMI side of all this is in [docs/hmi-people-and-stock.md](../docs/hmi-people-and-stock.md).

## Speech and switching

Every reply can be spoken. Each answer from `/voice`, `/voice/text` and the confirm and cancel
buttons has a `speech_url`: `GET` it for a WAV of the reply, in the voice in use. It is made on
the Jetson as soon as the reply is ready, so it is usually waiting by the time the HMI asks.
`POST /speak` with `{"text": "..."}` speaks anything else. Units are read as words ("2 L" is
"2 litres", "₹45/kg" is "45 rupees per kilogram").

- **Voices** are listed in `models.yaml` under `voices:` (`GET /voices`). Engines: `piper`
  (local, on the Jetson, about 3× faster than real time there), `gemini_speech` (below) and
  `openai_speech` (any OpenAI-compatible `/audio/speech` API). Without a `voices:` section there is one voice,
  `sara` (Piper, en_US-lessac-medium). Piper voice files go in `data/voices` (on the Jetson,
  `/srv/sara/config/voices`): `python -m piper_tts.download_voices --download-dir <folder>
  en_US-lessac-medium hi_IN-priyamvada-medium`.
- **The voice menu** (`GET /voices`) has one voice per kind: `sara` (local) and
  `sara-gemini-lite` (Gemini). Each answers in the language spoken. The local one hands spoken
  Hindi to the local Hindi voice (`sara-hindi`). Gemini speaks both itself, and when it can't, the
  local voice of that language speaks: English Piper never reads Hindi. Voices marked
  `menu: false` (`sara-hindi`, `sara-gemini`, `sara-gemini-2.5`) aren't offered; a stored choice
  of one stands for its menu voice of the same engine. `GET /voices?all=true` lists them all.
- **Gemini voices** (`gemini_speech`: `sara-gemini-lite`, `sara-gemini`, `sara-gemini-2.5` in
  `models.example.yaml`) sound natural and keep one voice (Kore) for English and Hindi
  (`languages: [hi]`: spoken Hindi gets the reply in Hindi from the same voice). Leave out
  `options.style`: the 3.8 models read a style instruction aloud. Each reply takes about 3–5 s
  on Gemini 3.8 Flash Lite or Flash (12–30 s on 2.5) and needs the internet and the Gemini key.
  The free tier allows 10 replies a day per model (and 3 a minute), so daily use needs billing
  (about ₹0.15–0.25 a reply). When a Gemini voice can't speak (no internet, no quota, too slow:
  `options.timeout`, 10 s), its `fallback` (Piper) speaks instead, in Hindi too when there's a
  Piper Hindi voice; that recording isn't kept, and the fallback speaks straight away for a
  minute, or until the quota resets when Gemini says so (at most a day). Choosing the voice
  again with `PUT /settings` tries it at once.
- **Switching.** The voice and the models for commands, listening and photos can be changed
  while SARA runs: `GET /settings` shows each choice, where it comes from (`set`, `env` or
  `default`) and the options; `PUT /settings` with `{"voice": "sara-gemini-lite"}` or
  `{"command_model": null}` (back to the .env choice) changes them. By voice: "switch to the
  Gemini voice", "use the fast model for photos". Undo works for both.
- **Used-up quotas.** When a model's quota runs out (Gemini's free tier: a daily limit per
  model), SARA doesn't retry or wait: that model rests until the time the provider gives, and its
  `fallback` in models.yaml is used meanwhile (each Gemini model has its own free quota). With no
  fallback left, it says so at once. Choosing the model again with `PUT /settings` tries it at
  once.
- **In the language spoken.** Spoken (or typed) Hindi and Hinglish get the reply said in Hindi,
  by a voice whose `language` is `hi`: the command model puts the English reply into Devanagari
  first (in the background; the screen keeps the English text). English stays English. If it
  can't, the reply is said in English. A chosen Hindi voice always says replies in Hindi.
- Spoken replies are kept in `data/speech` up to `SARA_SPEECH_CACHE_MB` (50 MB), so the same
  reply isn't made twice. In Docker, mount a folder there (on the Jetson,
  `./speech:/data/speech`); without one, a temporary folder is used and cleared on restart.

## Shopping apps and the cheapest way to buy

`POST /shops/plan` (by voice: "what's the cheapest way to buy the list?") splits the open
shopping list over the apps and shops where it costs least, and says why. It compares:

- **Today's app prices** from the shopping apps switched on. Only apps with an official
  connection are used: Zepto and Swiggy Instamart (both MCP servers). Blinkit, BigBasket and the
  rest have none, and unofficial ones can break their terms, so they are priced from your bills.
- **Your own history**: every store you bought the item at (bills, typed purchases, `POST
  /prices`), newer prices counting more. Shops and markets count as going "outside".
- **What each order costs on top**: delivery (and from how much it's free), packaging,
  handling and small-cart fees, from `shops.yaml`, corrected by every bill an app shows; for a
  store without rules, the charges on your past bills. Moving an item can make delivery free,
  so the split is chosen with the fees in.
- **A trip outside** only when it saves at least `outside_min_saving` (₹50) in total.
- **Tastes** (see "Preferences" below): diet rules and hates leave a product out; likes,
  dislikes, wanted qualities and the category's budget style weigh it; another brand than usual
  counts 5% dearer.
- **Public ratings**: Instamart's star ratings (also used for the same product on Zepto), and
  reviews looked up on the web by Gemini with Google Search (`POST /reviews/lookup`, or the plan's
  `look_up_reviews`; each answer is kept for 90 days). Products rated below 3.5 stars by 20 or
  more people are left out.

Nothing orders: SARA advises. `POST /shops/{id}/bill` fills that app's cart and returns the exact
bill (no order). Zepto's cart there is separate from the app on your phone; Instamart's is the
same cart, so it asks for `replace_app_cart: true`.

Setting up (once per app): copy `shops.example.yaml` to `shops.yaml` (on the Jetson,
`/srv/sara/config/shops.yaml`), then sign in on the Jetson through an SSH tunnel:

```bash
ssh -L 8765:localhost:8765 sara@192.168.1.8        # on the laptop, keep it open
docker compose run --rm -p 127.0.0.1:8765:8765 backend python -m app.shops.signin zepto --listen 0.0.0.0
# open the printed address on the laptop, sign in with phone and OTP, then:
docker compose run --rm backend python -m app.shops.signin zepto --addresses   # put the id in shops.yaml
```

The sign-in is saved in `data/shops/<id>.json` (mode 600; in Docker mount a folder there, e.g.
`./shops:/data/shops`). Never commit it. Instamart is off in `shops.example.yaml`: Swiggy's
manifest says third-party app development "is not permitted at this time", so ask
builders@swiggy.in before switching it on. See [docs/shopping-apps.md](../docs/shopping-apps.md)
for the screens.

## Preferences

What the household likes, worked into every choice SARA makes (`app/prefs/`; for the HMI:
`docs/preferences.md`).

- **Said** (voice or `/preferences`): likes and dislikes of a product, brand or category, by one
  person or everyone ("I don't like Harvest Gold", "Raj loves Amul butter", "the new toothpaste is
  better than the old one"). Old opinions count less (half their weight is lost after
  `SARA_PREFERENCE_HALF_LIFE_DAYS`, 365, never more); saying it again refreshes it.
- **Diet rules and allergies** (`/preferences/rules`, "Raj is vegetarian", "I'm allergic to
  peanuts"): a product that breaks one is never picked. For an allergy (`strict`), one that can't
  be confirmed safe is picked only when no safe one can be had, with "check the label". Products
  are checked from Open Food Facts labels, then the name, then a model (`SARA_TRAIT_MODEL`, else
  the command model; at most `look_up_traits` products per plan, answers kept 180 days).
- **Qualities** ("low sugar biscuits", "no palm oil") choose, not just nudge: only products known
  to have a wanted one compete (all of them when none does, and SARA says so); ones known to have
  an avoided one are left out while another is there. **How to spend** per kind of thing
  ("cheapest detergent, best coffee"): with best, the liked or best-rated option up to
  `best_max_times` (2) the cheapest. A kind matches a category or words in the product's name.
- **Learned** (never blocks, fades away over `SARA_LEARNED_HALF_LIFE_DAYS`, 120): a brand bought
  again and again is liked a little; one tried once and then replaced is "not keen"; swapping
  the planner's pick (`PUT /shops/{id}/choices`) counts too. "A is better than B" makes B count
  less.
- **Everyone at home**: for shared things the opinions add up, so the choice that suits
  everyone best wins; only a hate (or a diet rule) leaves it out. For something on the list
  for one person, their dislike leaves it out.
- **"How did you like it?"**: when the first pack of something tried instead of another brand is
  finished, SARA asks once (by voice, or a card from `GET /preferences/questions`).
- **Where it's used**: the shopping plan (and "why Britannia?", "why not Amul?"), run-out alerts
  (`suggestion`: a better-liked or cheaper alternative), "what do I like?", and
  `GET /preferences/summary` (short lines for prompts, kept within `max_chars`).

## Getting to know someone

After "add Raj" (or "get to know me", "get to know Raj"), SARA has a short, casual chat with
them (`app/profile/chat.py`): one easy question at a time about what they do and their day,
favourite foods, anything they don't eat, tea or coffee, cooking, hobbies, and things to keep
stocked. It reacts to each answer and picks the next question from what was said, up to
`SARA_PROFILE_CHAT_MAX_QUESTIONS` (8), then reads back what it noted.

- What it hears is saved by ordinary commands, so each answer can be undone ("undo"): likes as
  preferences, diet rules and allergies after a yes, and the rest as facts about the person
  (`GET/POST /people/{id}/about`, `DELETE /people/{id}/about/{fact_id}`; "Raj plays cricket on
  Sundays" by voice too). Facts show in `/preferences/summary` ("About Raj: ...").
- "skip" moves on and "stop" or "that's all" ends it, with no model call. Saying something else
  ("add bread to the list") ends the chat, and it is done as usual. While a chat is open, what
  is said counts as that person's answer, whoever is picked on the screen. Nobody answering for
  `SARA_PROFILE_CHAT_IDLE_SECONDS` (300) drops it.
- On the screen: `POST /people/{id}/chat` starts it, `GET` shows it, `POST .../chat/answer`
  takes an answer, `POST .../chat/stop` ends it. A diet rule waits for `POST
  /voice/{id}/confirm` or `/cancel`, then the chat goes on.
- Spoken answers are kept on the Jetson in `data/voice-samples/<person>/` (readable by SARA only,
  never sent anywhere, at most `SARA_VOICE_SAMPLES_MAX`, 20, each), for recognising voices
  later. `GET/DELETE /people/{id}/voice-samples`; deleting the person keeps them (SARA remembers
  them, see People). Turn it
  off with `SARA_KEEP_VOICE_SAMPLES=false`, or the chat with `SARA_PROFILE_CHAT=false`.
- One model call per answer, about 1.1k input tokens (`SARA_PROFILE_CHAT_MODEL`, else the
  command model).

## SARA's personality

Every reply is said SARA's way (`app/persona/`): caring and warm at heart, with her own moods,
and a bond with each person that grows from how they treat her. Nerdy talk gets nerdy back, care
gets care, rudeness and insults get roasted (no holding back, and she holds a grudge until
an apology), and flirting is sometimes dodged, sometimes played along
with (more often the closer she is to them). With time she decides for herself how she wants to
be with each person.

- One model call per reply (`SARA_PERSONALITY_MODEL`, else the command model; about 800 input
  tokens). It sees who is talking (the person picked or named), her note on how she is with
  them, what she knows about them, the last `SARA_PERSONALITY_HISTORY` (3) exchanges, their tone
  of voice (from the speech call) and the plain reply. A reply in Hindi comes from the same
  call, so it takes no extra translation call.
- The plain reply is the truth: hers is used only when it keeps every number and name, still
  asks when the plain one asks, and isn't too long. A failing, resting or slow model (more than
  `SARA_PERSONALITY_TIMEOUT`, 5 s) gives the plain reply, so commands never fail because of it.
- Her bond with each person (warmth, trust, play, flirt, annoyed, from -100 to 100) moves at most
  10 per exchange; annoyance halves every `SARA_BOND_ANNOYANCE_HALF_LIFE_HOURS` (6). She rewrites
  her note on how to be with someone at the first talk, after 3, 6 and 12 talks, then every 10,
  and after a big moment. Small talk ("thanks", "how's it going") is answered as herself. Her
  mood (one for the home) fades back to content within about 3 hours. New things people tell
  her are kept as facts about them.
- Part of SARA, not a setting: nothing on the screen or in `PUT /settings` changes her moods or
  how she is with someone; only how she's treated (and time) does. To look behind the scenes,
  read only: `GET /people/{id}/bond`. Deleting the person (or undoing "add Raj") removes it.
- `SARA_PERSONALITY=false` gives the plain replies.

### Talking to SARA

Not everything is a chore: greetings, chat and questions are answered by SARA as herself.
- The command model tells talk apart: a greeting, chat or a question (`talk`), the weather
  (`weather`), a fact worth checking (`look_up`), something she can't do (`cant_do`, with the
  reason), or something she didn't catch or that was cut off (`unclear`, with a question back).
  It sees the last 3 exchanges from the past 10 minutes, so follow-ups work ("aur kal?").
- She answers questions from what she knows (recipes, maths, advice), up to about 60 spoken
  words; when a fuller answer helps (a recipe's steps) it comes as `details` for the screen.
  Home actions stay at about 30 words.
- Free lookups, no keys (`app/lookup/`, `SARA_LOOKUPS`): the weather from Open-Meteo, for the
  home city (`SARA_HOME_PLACE`, Bengaluru; `PUT /home` changes it) or a place named; facts from
  Wikipedia. Only the place or topic is sent, never anyone's name. Live news, scores and prices
  aren't available yet: she says so.
- Only her name ("SARA", "Hey SARA") gets "Haan, bolo?" straight away, with no model call.
- Talk waits up to `SARA_PERSONALITY_TALK_TIMEOUT` (8 s) for her; if her reply fails, she says a
  short line of her own ("My brain's lagging a bit, ask me again?"), never "can't do that".
- Limits, in character: roasts, flirting and teasing stay; explicit sexual talk, dangerous
  how-tos and asks for money get a joke and a dodge; health and legal worries get the general
  idea and "see a doctor or lawyer".
- `listening` in the voice answer is true when she asked something (or was only called by
  name): the screen keeps the mic open for the answer.
- Cost: talk is 2 model calls (3 when spoken), like a command; her name alone is none.

## Reminders and the morning summary

Each person's day (`app/planner/`). Times are local (the box's time zone), kept in UTC.
- Reminders by voice: "remind me to call mom at 6", "kal subah 7 baje gym yaad dilana", "every
  weekday at 9 remind Raj to take vitamins", "remind us to lock the door at 10" (everyone).
  The command model works out the time from the current time in its prompt; a time already
  gone means the next time it comes round. With no time, or "me" from an unknown speaker, she
  asks. Confirmed like other changes, and undoable. Also "what are my reminders?", "I've called
  mom" / "le li" (done), "cancel the gym reminder", "move the gym reminder to 8", "make it every
  day" (`change_reminder`).
- Repeats: daily, weekdays, weekly, monthly ("every month on the 5th"; the 31st falls on a short
  month's last day), yearly (birthdays), or days of the week (`mon,thu`). Once said or done, the
  same reminder moves on to the next time.
- Snooze: "baad mein", "10 minute baad", right after a reminder is said. Announcements are logged
  in the conversation (`source` `announcement`), so the next words are understood with it. It
  comes back at the time asked (10 minutes if none); for a repeating one, a one-off copy is made
  and the repeat goes on. Saved without a yes/no; undoable.
- Important reminders ("it's important", medicine, bills: `strict` in the command, `important`
  on the screen) are asked about again 20 minutes after being said, at most 2 more times, until
  they're marked done. Then they're missed.
- "Remind me to buy milk" also puts milk on the shopping list (the command model is told; a
  fallback adds it when it doesn't).
- Each person's morning summary: weather for the home city, today's reminders (theirs and
  everyone's), their work and routine facts, their own things running low, the home's top 3, and
  what expires today or tomorrow, collected without a model; she says it in about 60 words (one
  model call), with the full lines as `details`. It's given the first time they talk to her each
  morning, from `morning_at` (default 05:00) until noon: a greeting gets the summary as the
  reply; any other command is done, and the summary waits in `GET /announcements` for right
  after. Also "what's my day?". `PATCH /people/{id}` `morning_at`, or "give me my morning summary
  from 7"; null or "stop the morning summary" turns it off.
- The household summary: once a day at `summary_at` (`PUT /home`, default 08:00, null = off),
  through `/announcements`, kind `household`: the weather, everyone's reminders, what's expiring
  and the home's top 3; nothing personal. Skipped if not said within 2 hours.
- Quiet hours (`PUT /home` `quiet_from` / `quiet_until`, default 23:00 to 07:00, both null =
  off): only reminders set for that very time are said (within 5 minutes of it); nudges and
  summaries wait.
- Delivery: the HMI polls `GET /announcements`. Due items come with her words (made once, then
  kept: polling costs nothing), a `speech_url`, and `listening` (true for reminders: keep the mic
  open); `POST /announcements/{id}/said` marks one said. A reminder not said within 2 hours is
  missed, and her next reply to that person starts with it ("You missed a reminder: call mom
  (6 pm).").
- Deleting a person deletes their reminders; restore defaults clears all of them and puts the
  summary time and quiet hours back.
- Cost: one model call per reminder said (and per nudge), one for the household summary a day,
  and one per person who talks to her before noon; the weather is free.

## Cooking from what's at home

`app/meals/`: the commands model knows dishes and what they need; the code decides what's at home.
- "What can I make for dinner?" / "aaj kya banau?": up to 3 dishes from the stock (one model
  call), the ones that can be made fully first, preferring what expires soonest. The best one is
  said; all three are in `details`.
- "I want to make paneer butter masala": what's there, what's missing, and whether it can be made
  anyway ("No cream, but Amul Milk will do (less rich). It works without kasuri methi."). What's
  missing is offered for the shopping list with the usual yes/no; a yes adds exactly that.
- Only the stock counts: an ingredient is there only when that product is in stock with enough
  left (units converted); anything else, salt and spices too, is missing. Water never is.
  Someone's personal stock is only used when cooking for them. Each ingredient is `must` or not
  (it can be done without, not quite the same), with a swap from the stock where one fits.
- Diet rules and allergies of whoever eats (everyone at home, or "for me") are in the prompt and
  checked again on the answer: a dish that breaks one is left out.
- Each dish is kept as a recipe (for the servings asked; scaled for others), so asking again,
  "how do I make it?" (the steps go to `details`), "we made rajma" and the plan use the same
  ingredients without another model call.
- "We made rajma chawal": what it used comes out of the stock after a yes (undoable), and a
  planned meal of it is marked cooked.
- The meal plan: "plan this week's dinners" (one model call; saved straight away; what the week
  needs, added up over the days, is offered for the list), "what's for dinner tonight?", "make
  Wednesday's dinner rajma", "skip Friday". A new plan for the same days replaces the old one;
  past days are kept a month.
- The morning summary says today's planned meals and whether everything's there; with nothing
  planned and food expiring within 2 days, one dinner idea for it (made once a day, waited for at
  most 15 s; left out if the model can't).
- Deleting a person deletes their own plan; restore defaults clears plans and recipes.
- Cost: one model call per question about food (none for a kept recipe), one per plan, and at
  most one a day for the dinner idea.

## Knowing who is talking (voice recognition)

`app/voiceid/`: on the Jetson only, no cloud and no cost per command.
- A speaker model (3D-Speaker CAM++, ~30 MB, via sherpa-onnx on the CPU) turns a recording into a
  voiceprint. Put the `.onnx` file in `voiceid/` next to models.yaml (on the Jetson,
  `/srv/sara/config/voiceid/`), or set `SARA_VOICEID_MODEL` (`off` turns it off). Without it,
  nothing changes.
- Each person's prints come from their kept chat answers (made at startup for old ones), "learn
  my voice" (`GET`/`POST /people/{id}/voice`), and `/voice` commands she was sure about (with the
  picker agreeing, or none), at most 30 of those per person.
- Every `/voice` recording is compared while it is transcribed (about 0.1 s). A person's score is
  the mean of their 3 best matches. She is sure at `SARA_VOICEID_SURE` with a lead of
  `SARA_VOICEID_MARGIN` over the next person; unsure from `SARA_VOICEID_MAYBE`; below that, it's
  nobody she knows.
- Sure: that person, even when the picker says someone else. Unsure: the picker, if any. With no
  picker, and only when it matters ("remind me", "my soap", "what's my day?", tastes, her good
  morning summary), she asks "Sorry, I couldn't quite tell who that was. Prateek or Raj?". The
  answer (the name said or typed, a button, or a voice she's sure of) has what waited done as
  them. Anything else drops the question.
- The answer has `speaker` (`id`, `name`, `how`: voice / picker / asked, `sure`).
- Prints are deleted with the person (kept with them when SARA remembers someone deleted), with
  their deleted recordings, and by restore defaults. A returning person who says "yes, that's
  me" but clearly sounds like someone else gets a fresh start.

## Restore defaults

Clears the household back to a fresh SARA, once two people agree: each gets a 6-digit code by
email, and both codes are needed. On the screen only, never by voice.

- **Cleared:** everyone's profiles, what SARA knows about them, her bond with each person (and
  with people deleted before), voice recordings, likes, diet rules and other preferences,
  routines, the stock and the shopping list, every `PUT /settings` choice (voice, models, apps
  on/off, her mood) and the spoken-reply cache. Products go back to shared, with the default
  warning time.
- **Kept:** the training archive (`data/dataset/`, `data/uploads/`), what was said to SARA (with
  the names taken off), the AI's guesses and the AI-call log, the product catalog and prices,
  bills and spending, and the shop app sign-ins. Undo can't reach past a reset.
- **How:** `POST /reset/start` with both approvers' emails (exactly the two configured, any
  order) emails a code to each; `POST /reset/{request_id}/confirm` with both codes, within
  `SARA_RESET_CODE_MINUTES` (10), does it. 5 wrong tries void the request; at most 3 requests an
  hour. Both approvers get an email when it's done. Codes are kept only as hashes in memory: a
  restart voids a request.
- **Backup:** just before clearing, the database and the voice recordings are copied to
  `data/database/reset-backups/<time>/` (on the Jetson, `/srv/sara/database/reset-backups/`) and
  deleted after `SARA_RESET_BACKUP_DAYS` (7).

Set up in the env file (never in git):

```
SARA_RESET_EMAILS=first@example.com,second@example.com
SARA_SMTP_USER=the.sending.account@gmail.com
SARA_SMTP_PASSWORD=the app password
# SARA_SMTP_HOST=smtp.gmail.com  SARA_SMTP_PORT=465  SARA_SMTP_FROM= (empty: the user)
```

The Gmail app password: on the sending account turn on 2-Step Verification, then
myaccount.google.com/apppasswords, make one named "SARA" and paste the 16 letters (spaces don't
matter). It only sends mail; remove it there to stop. `GET /reset` says `ready: true` once
everything is set (the emails are never shown).

## Try grocery photos from the terminal

```bash
.venv/bin/python -m app.ingest.cli photo.jpg                 # barcodes first, then the default AI model
.venv/bin/python -m app.ingest.cli back.jpg --single-item    # a known barcode needs no AI call
.venv/bin/python -m app.ingest.cli photo.jpg --barcodes-only # scan and look up only
.venv/bin/python -m app.ingest.cli --bill invoice.pdf        # read a bill (photo, screenshot or PDF)
.venv/bin/python -m app.ingest.cli haul.jpg --bill bill.jpg  # a trip: bill lines matched to the photo
.venv/bin/python -m app.ai.cli photo.jpg --all               # AI only, compare every model
```

Barcodes are read on this machine (zxing-cpp) from the original photo. Unknown ones are looked
up in your catalog, then Open Food Facts / Open Beauty Facts (`SARA_BARCODE_SOURCES`), and the
answers are cached in `sara.db`. Barcode facts (brand, size) win over the AI's guesses.

## Test

```bash
.venv/bin/pytest -q
```

## Database changes

Edit `app/db/models.py`, then create a migration and review it:

```bash
.venv/bin/alembic revision --autogenerate -m "describe the change"
```

The app applies migrations automatically when it starts.

## Docker (Jetson)

The Jetson runs it from `/srv/sara/compose.yaml` (service `backend`), with `database/`,
`dataset/` and `uploads/` mounted under `/data`, settings in `/srv/sara/config/models.yaml`
and keys in `/srv/sara/secrets/sara.env`. After pulling new code:

```bash
cd /srv/sara && docker compose up -d --build backend
```
