# What the touch screen needs: done and still to do

This compares what SARA's backend can do with what the Pi app does now. It was checked against
the `home-app` branch at commit 8b48a20 ("Use the Jetson inventory, add 'Hey Sara' and confirm
voice commands"). Each row says which calls it uses and where the details are.

Things to know first:

- Every call needs the header `X-Sara-Token` (see `pi-voice-setup.md`). Only `/health` doesn't.
- The Jetson's API is plain HTTP on the home network. Never open it to the internet.
- Try any call from a browser at `http://<jetson>:8000/docs`.
- Text that SARA says (`reply`, `summary`, `notes`, `text`) is ready to show as it is. Don't build
  sentences from the other fields.
- `home-app` was last merged with `main` at 39e0e87. Merge `main` again before starting: the
  backend changed a lot since then.

Status: ✅ done, ◐ partly, ✗ not yet.

## Still to do, most useful first

1. **Pass on the new voice answer fields** (`speech_url`, `yes_means`, `no_means`) in
   `jetson.heard()`, then play the reply and label the either-or buttons. Right now a question
   like "Should it be just yours, or shared?" shows Yes and No, which mean the wrong things there.
2. **Who is speaking.** Send `?person=` on `/voice` and `/voice/text`.
3. **Undo button.**
4. **The buying plan, with "why?".**
5. **Tastes:** a card per person, diet rules and "how did you like it?" cards.
6. **Getting to know someone:** the chat card after adding a person, and "About" on their card.
7. **Running-low alerts.**
8. **Each person's own stock and list items.**
9. **Reminders and the morning summary:** poll `/announcements`, say what's due with the mic
   left open after reminders, and turn the music down while SARA speaks (section 10).
10. **Knowing voices:** show `speaker`, the name buttons for "Prateek or Raj?", and the "Learn my
   voice" card (section 11).
11. **Playing music:** send `X-Sara-Music: 1` and act on the `music` field (section 12).
12. **Cooking:** the "What can I cook?" button, dish cards, the recipe view, "We made this" and the
   week's meal plan (section 13).
13. **The voice menu:** build it from `GET /voices`, which now has two voices (section 14).
14. **Groceries from the pantry camera**, and the rest of the draft review: add an item, "not
   kept", price and expiry, who shopped and the store, and whose a personal item is (section 3).

## 1. Voice

| Feature | Calls | Details | Status |
|---|---|---|---|
| Talk on the screen and phone: what was heard and SARA's reply | `POST /voice`, `/voice/text` | `pi-voice-setup.md` | ✅ also "Hey Sara" |
| Yes / No when SARA asks before changing something | `POST /voice/{id}/confirm`, `/cancel` | `pi-voice-confirm.md` | ✅ tap or say it |
| Play the spoken reply | `speech_url` in the answer | `pi-speech.md` | ✗ `heard()` drops `speech_url` |
| Either-or questions ("just yours, or shared?"): button labels from `yes_means` / `no_means` | voice answer fields | `hmi-people-and-stock.md` | ✗ dropped; shows Yes/No |
| Undo button | `POST /voice/undo` | `README.md`, Voice | ✗ |
| Who is speaking: a picker, or each phone sends its owner | `?person=` or `X-Sara-Person` | `pi-profiles.md` §1 | ✗ |
| Recent commands | `GET /voice/history` | `README.md`, Voice | ✗ |

Who is speaking matters more now. "I don't like this" is saved for that person, "my soap" finds
their soap, and "why?" answers say "you". Without it, opinions are saved for the whole home and
"for me" gets "Who is speaking?" back.

**Record at 16 kHz.** The recordings sent to `/voice` are 8 kHz today, which is phone quality.
Voice recognition (coming next) and speech-to-text both work better at 16 kHz. Record 16 kHz,
mono, 16-bit WAV. The files stay small, about 32 KB per second.

## 2. Stock and the shopping list

| Feature | Calls | Details | Status |
|---|---|---|---|
| Stock list, with + and − | `GET /inventory`, `POST /inventory/lots`, `POST /inventory/products/{id}/use` | `hmi-people-and-stock.md` | ✅ |
| "Use these first" (expiring soon) | `next_expiry` from `GET /inventory` | | ✅ worked out on the Pi |
| Each person's own stock (soap, shampoo) | `personal`, `owners` in `GET /inventory` | `hmi-people-and-stock.md` | ✗ only the total is shown |
| Shopping list: add, mark done | `GET/POST /shopping`, `POST /shopping/{id}/done` | `hmi-people-and-stock.md` | ✅ |
| List items for one person ("juice for Raj") | `for_id` on `/shopping` | `hmi-people-and-stock.md` | ✗ |
| "How did you like it?" after − empties the first pack of something new | `question` in the `/use` answer | `preferences.md` §4 | ✗ see below |
| Running low, with a better buy suggested | `GET /alerts` (`suggestion`) | `pi-profiles.md` §2, `preferences.md` §6 | ✗ |

When − takes the first pack of something new down to zero, SARA asks once: "How did you like
the new Colgate Toothpaste?". The `/use` answer then has `question` set. `adjust_item` in
`server/jetson.py` can pass it on, and the screen can show it as a card (see §5). Nothing breaks
if it's ignored: the question also waits in `GET /preferences/questions`.

## 3. Adding groceries

Nothing goes into the stock until someone confirms the draft. The phone does the basic review
already. The touch screen's camera doesn't make drafts yet, and some review steps are missing.

| Feature | Calls | Status |
|---|---|---|
| Photos and bills, then a draft to check and confirm | `POST /drafts`, `PATCH /drafts/{id}/items/{id}`, `/confirm`, `/discard` (`README.md`, Bills) | ✅ on the phone |
| A pantry-camera photo made into a draft | The Pi already takes the photo (`/capture`). Send it as `files` to `POST /drafts`. Add `single_item=true` when one product is held up (a known barcode then skips the AI), and `hints` if you want ("Blinkit order"). It takes 10–60 s, so show a spinner. Then open the same review as on the phone. Don't use `POST /camera/draft`: the Jetson has no camera set up. | ✗ the photo is only shown |
| Add a missed item | `POST /drafts/{id}/items {"name": "Bread", "count": 1, "count_kind": "package"}` | ✗ |
| "Bought, not kept" (a carry bag, a gift) | `PATCH .../items/{id} {"add_to_stock": false}`: the item is recorded in spending but not put in stock. The draft already shows it as `keep`. Give it a switch. | ✗ |
| Price and expiry on an item | `PATCH .../items/{id} {"price": 45, "expires_on": "2027-01-10"}`. Without an expiry, the product's usual shelf life sets one. | ✗ |
| Who shopped, the store, the date | `PATCH /drafts/{id} {"person_id": 2, "store_id": 3, "purchased_at": "..."}`. Stores come from `GET /stores`. | ✗ |
| Whose a personal item is | An item with `personal: true` (soap, a razor) gets a "Whose?" picker: `PATCH .../items/{id} {"owner_id": 3}`. Left empty, it goes to whoever shopped. Shared items don't need the picker. | ✗ new |
| Add the bill later | `POST /drafts/{id}/bill` with the bill files (one bill per draft; a 409 says it already has one) | ✗ |
| After confirming | The answer has `lots` (what went into stock) and `purchase`. Bought items are ticked off the shopping list by themselves, so reload the list and the stock. | ◐ only the count is shown |
| Barcode scan | The Pi reads it, then `GET /barcodes/{code}` | ✅ |

## 4. Buying

| Feature | Calls | Details | Status |
|---|---|---|---|
| "Cheapest way to buy": orders per app, fees, total, what was swapped and what was skipped | `POST /shops/plan` | `shopping-apps.md` §1 | ✗ |
| "Why?" under each item, with what was left out (in grey) | `GET /shops/plan/last` | `preferences.md` §5 | ✗ |
| "Not this one": pick another product for an item | `PUT /shops/{id}/choices` | `shopping-apps.md` §3 | ✗ |
| Check the exact bill on an app (optional) | `POST /shops/{id}/bill` | `shopping-apps.md` §2 | ✗ |
| Apps on and off | `GET /shops`, `PUT /shops/{id}` | `shopping-apps.md` §4 | ✗ |

SARA doesn't place orders. The plan is for you to order yourself. Until the screen has this,
it already works by voice: "what's the cheapest way to buy the list?".

## 5. Tastes (a card per person)

| Feature | Calls | Details | Status |
|---|---|---|---|
| Summary at the top of the card | `GET /preferences/summary?person_id=` | `preferences.md` §7 | ✗ |
| Likes and dislikes, plus what SARA learned (learned rows can't be deleted) | `GET /preferences?person_id=&include_learned=true`, `POST`, `DELETE` | `preferences.md` §1 | ✗ |
| Diet rules and allergies, shown clearly. Ask "are you sure?" before removing an allergy | `/preferences/rules` | `preferences.md` §2 | ✗ |
| Qualities ("low sugar biscuits", "no palm oil") | `/preferences/qualities` | `preferences.md` §3 | ✗ |
| How to spend per kind of thing (cheapest, balanced, best) | `/preferences/styles` | `preferences.md` §3 | ✗ |
| "How did you like it?" cards | `GET /preferences/questions`, answer with `POST /preferences` (`question_id`), skip with `DELETE` | `preferences.md` §4 | ✗ |

All of these work by voice already ("Raj is vegetarian", "what do I like?"). Qualities and "best"
now decide the pick, not just nudge it, so a small "low sugar" tag on the plan screen would help.

## 6. People

| Feature | Calls | Details | Status |
|---|---|---|---|
| List and add people: **first and last name, both required** | `GET/POST /people` with `first_name`, `last_name` | `hmi-people-and-stock.md` | ✗ by voice only ("add Raj Sharma") |
| Getting to know someone: a chat card after adding them, or a "Get to know" button | `POST /people/{id}/chat`, `.../chat/answer`, `.../chat/stop` | `README.md`, Getting to know someone | ✗ by voice it works already |
| "About": what SARA knows about them, with ✗ to delete and + to add | `GET/POST /people/{id}/about`, `DELETE /people/{id}/about/{fact_id}` | `README.md`, Getting to know someone | ✗ |
| Rename or delete someone | `PATCH`, `DELETE /people/{id}` | | **Don't add yet** |

Rename and delete wait until there is a sign-in on the screen. Deleting someone deletes their
tastes, rules and routines, but SARA still remembers them (how she feels about them, what she
learnt, their voice). When the delete button comes, its confirm text should say so: "Delete Raj
Sharma? SARA will still remember you if you come back."

**Names.** The add form needs two fields, first name and last name, both required (one name is
refused with 422). Show `name` (the full name) on cards and in the picker; `first_name` is how
SARA talks to them.

**Her name questions come by themselves.** Nothing new to build:
- Someone added before last names were asked gets "By the way, Raj, sorry, I never asked your
  last name..." at the end of a reply. Their next answer is taken as the last name.
- A new profile with the name of someone deleted before gets "Wait, Raj Sharma? Are you the Raj
  Sharma who was here before?", as the first question of their chat card, or at the end of a
  reply. Yes or no (said, typed or tapped as text) answers it.
- These come with a `chat_id` like any chat question. Yes/No buttons that send "yes"/"no" are
  optional.
- If two people share a first name, sending just "Raj" as `X-Sara-Person` gets 409 "Which Raj:
  ...": send the id or the full name.

**The chat card.** By voice nothing new is needed: after "add Raj" and yes, the reply already
asks the first question, and answers go through `/voice` as usual. On the screen, after adding
someone (or from a "Get to know" button on their card), call `POST /people/{id}/chat` and show:

- `reply` (and play `speech_url`), a text box and a mic button for the answer (`POST
  .../chat/answer` with `{"text": ...}`), and Skip and Stop buttons (send "skip", or `POST
  .../chat/stop`);
- `noted`: what was saved so far, as small chips;
- when `pending` is true, ✓ and ✗ for `command_id` (`/voice/{id}/confirm` or `/cancel`): their
  `reply` already carries the next question;
- when `status` isn't `open` any more, the last `reply` (what was noted) and a Close button.
- `asked` of `max_questions` can be a small progress line.

## 7. Status and settings

| Feature | Calls | Details | Status |
|---|---|---|---|
| Wi-Fi, speaker and mic, connecting a phone, "Hey Sara" on and off | on the Pi | | ✅ |
| Spending: week, month, last month, year | `GET /spending?period=` | | ✅ on the phone |
| SARA's voice and AI models | `GET /voices` (section 14), `GET /models`, `PUT /settings` | `README.md` | ✗ can wait |
| AI use this week: calls and tokens | `GET /ai/usage?days=7` | `README.md` | ✗ can wait |
| Restore defaults | `GET /reset`, `POST /reset/start`, `POST /reset/{id}/confirm` | below, `README.md` | ✗ new |

**Restore defaults** (Settings, at the bottom, red). Shows `GET /reset`'s lists: what's cleared
(`clears`) and what's kept (`keeps`). If `ready` is false, say "Not set up on the Jetson yet".
Otherwise:

1. two email fields, then "Send codes" (`POST /reset/start` with `{"emails": [..., ...]}`);
2. two 6-digit code fields, with a countdown to `expires_at` (10 minutes), then "Restore
   defaults" (`POST /reset/{request_id}/confirm` with `{"codes": [..., ...]}`, in any order);
3. on success, show what was cleared and go back to the start screen: there are no people any
   more.

Errors: show the `detail` text (403 wrong emails or codes, with tries left; 410 expired or used
up, start again; 429 too many requests; 503 not set up or the email couldn't be sent). Never
store or prefill the emails on the Pi.

**Home city** (Settings). `GET /home` shows the city used for the weather (`place`, and
`resolved`, e.g. "Bengaluru, Karnataka, India"). A text field and Save send
`PUT /home {"place": "..."}`; show the `resolved` name it answers, or the `detail` on 422 (no
such place) or 503 (the weather service didn't answer).

## 8. SARA's personality (built in, nothing to tune)

| Feature | Calls | Details | Status |
|---|---|---|---|
| Show her reply as it comes: her own words, usually one or two sentences | `reply` | `README.md`, SARA's personality | ✅ nothing new |
| Play her spoken words: `speech_url` says exactly her words (in Hindi when asked in Hindi) | `speech_url` | `pi-speech.md` | ✗ same as Voice, "Play the spoken reply" |
| Tell her who is talking: it decides how she treats them | `X-Sara-Person` or `?person=` | `pi-profiles.md` §1 | ✗ same as Voice, "Who is speaking" |
| Send the recording, not just the text: she reads the tone of voice from the audio | `POST /voice` | `pi-voice-setup.md` | ✅ |

Rules for the screen:

- Her personality, moods and how she is with each person are part of SARA. **They can't be
  changed from the screen.** No sliders, no mood picker, no "be nicer" setting, no "reset her
  feelings" button. The backend has no call for any of that, on purpose.
- Don't show `GET /people/{id}/bond`. It's read only, for debugging from the Jetson.
- Show her reply exactly as it comes, even when she roasts someone who was rude. Don't soften it
  or filter it.
- If her model is slow or down she gives the plain reply. Nothing changes on the screen.

## 9. Talking to SARA (new fields on the voice answer)

SARA now chats, greets and answers questions. Nothing changes on existing screens; two new
fields come with every answer from `POST /voice` and `POST /voice/text`:

| Field | What to do | Status |
|---|---|---|
| `details` | When it's there (a recipe's steps, a longer answer), show it under the reply. Only `reply` is spoken. | ✗ new |
| `listening` | When true, SARA asked something (or was only called by name): keep the mic open for about 8 s without needing "Hey SARA" again, so the conversation can go back and forth; stop at silence. | ✗ new |

## 10. Reminders and the good-morning summary

New in the backend. Nothing changes on existing screens.

| What | How | Status |
|---|---|---|
| Say what's due | Poll `GET /announcements` every 30 s (like `/alerts`). For each item: show a card (`person`, `text`, and `details` below it when there), play `speech_url`, then `POST /announcements/{id}/said`, so it isn't given again. `kind` is `reminder`, `summary` (one person's, right after their first command of the morning) or `household` (everyone's, once a day). | ✗ new |
| Keep the mic open after a reminder | When an item has `listening: true` (reminders do), open the mic for about 8 s after playing it, as for answers with `listening`. Then "baad mein", "done" or "le li" is understood as being about that reminder. | ✗ new |
| Turn the music down while SARA speaks | While a `speech_url` plays (announcements and answers), lower the Spotify volume (`set_volume` in `hmi/app.py`), then put it back. | ✗ new |
| Reminders on each person's card | `GET /reminders?person={id}` (theirs and everyone's, soonest first, with `when` ready to show, e.g. "at 6 pm today", "every month on the 5th at 9 am"). Buttons: done (`PATCH /reminders/{id} {"status": "done"}`) and delete (`DELETE /reminders/{id}`). A small form to add one: `POST /reminders {"text", "person_id" (empty = everyone), "due_at", "repeat", "important"}`. `repeat` is none, daily, weekdays, weekly, monthly, yearly, or days such as `mon,thu`. `important` (a checkbox, "keep asking until done") makes SARA ask again every 20 minutes, twice at most, until it's marked done; show those with a mark. | ✗ new |
| Morning summary from | On each person's card, "Morning summary from" with a time picker, or off: `PATCH /people/{id} {"morning_at": "07:00"}` (null = off; before 12). It's given the first time they talk to SARA after that time, until noon. On from 05:00 for everyone by default; `GET /people` shows `morning_at`. | ✗ new |
| Household summary and quiet hours | In settings: "Household summary at" (`PUT /home {"summary_at": "08:00"}`, null = off) and "Quiet hours" from/until (`PUT /home {"quiet_from": "23:00", "quiet_until": "07:00"}`, both together; both null = off). `GET /home` shows all three. In quiet hours SARA only says reminders set for that time. | ✗ new |

By voice, all of this already works ("remind me to call mom at 6", "every month on the 5th remind
us to pay rent", "baad mein", "move the gym reminder to 8", "what's my day?").

## 11. SARA knows who is talking from their voice

New in the backend. The voice is compared on the Jetson only; nothing is sent anywhere.

| What | How | Status |
|---|---|---|
| Who SARA thinks is talking | The `/voice` (and `/voice/text`) answer has `speaker`: `{id, name, first_name, how, sure}`, or null when she doesn't know. Show it small, e.g. "Talking to Prateek". `how` is `voice` (she knew the voice), `picker` (the picker or phone said) or `asked` (she asked). When `how` is `voice` and the picker shows someone else, move the picker to them. | ✗ new |
| Voice or picker | Nothing to build: when she's sure of the voice, it wins over the picker; when she isn't, the picker wins. Keep sending `X-Sara-Person`. | ✓ backend |
| "Prateek or Raj?" | When she isn't sure and it matters ("remind me", "my soap", "what's my day?"), the reply asks "Sorry, I couldn't quite tell who that was. Prateek or Raj?", with `yes_means` / `no_means` set to the two names. Show the names as the two buttons: ✓ (`POST /voice/{command_id}/confirm`) is the first name, ✗ (`/cancel`) the second. Saying or typing the name works too. With three names, they're in `details`; with one, it's a plain yes/no ("Was that you, Raj?"). `listening` is true. | ✗ new |
| "Learn my voice" on each person's card | `GET /people/{id}/voice` gives `enabled` (false: no speaker model on the box, hide the card), `prints`, `enough` and 5 `sentences`. Show one sentence at a time with a record button; send each recording as the body of `POST /people/{id}/voice` (WAV). The answer has the new `prints` / `enough`, `kept` (false: too short or quiet, "try again") and `sounds_like` (it sounded like someone else: "That sounded like Raj. Is Prateek reading?"). At `enough`, show "SARA knows your voice". It's optional: she also learns from the getting-to-know chats and from commands she's sure about. | ✗ new |

**No "forget my voice" button yet.** That waits for authentication, like rename and delete.

## 12. Playing music (the screen has the player)

New in the backend. SARA only works out what was asked for; the screen finds and plays it.

| What | How | Status |
|---|---|---|
| Say the screen can play music | Send the header `X-Sara-Music: 1` with `POST /voice` and `POST /voice/text` once the player works. Without it, SARA says she can't play music. | ✗ new |
| Act on `music` | The answer has `music`, or null when no music was asked for. Act on it after her reply has been spoken. `do` is: `play` (search for `name`, using `artist` and `kind` (song, artist, album or playlist) when given; `mine: true` means the speaker's own playlist, such as "my gym playlist", and `speaker` says who that is); `resume` (also "play some music" with nothing named); `pause`, `next`, `previous`, `louder`, `quieter`; or `volume` with `level` from 0 to 100. | ✗ new |
| Nothing found | Her reply ("Okay, Kesariya.") doesn't promise the music was found. If the search finds nothing, the screen says so. | ✗ new |

By voice: "Kesariya by Arijit Singh bajao", "play my gym playlist", "agla gaana", "gaana band
karo", "volume 40".

## 13. Cooking from what's at home

New in the backend. By voice it all works already ("what can I make for dinner?", "I want to make
paneer butter masala", "how do I make it?", "we made rajma", "plan this week's dinners", "what's
for dinner tonight?", "skip Friday"). On the screen:

| What | How | Status |
|---|---|---|
| "What can I cook?" button | `GET /meals/ideas?meal=dinner` (`meal` empty: the next one by the time; `servings`, `person` for "just me", `wish` such as "something quick"). Up to 3 `dishes`, best first. It takes a few seconds (a model call): show a spinner. A 503 means the model can't be reached: show its `detail`. | ✗ new |
| A dish card | Each dish has `name`, `minutes`, `why`, `can` (`yes`: everything's there; `make_do`: it can be made, not quite the same; `no`: something it can't do without is missing), `have`, `short` (`name`, `have`, `need`), `missing` (`name`, `amount`, `must`, `instead`, `note`) and `line`, a ready summary. Mark `must` ones clearly; show `instead` as "use Amul Milk instead". Buttons: "Recipe", "We made this", and "Add missing to the list" (each with `POST /shopping`). | ✗ new |
| Checking a dish they name | A text box: `POST /meals/check {"dish": "paneer butter masala", "servings": 2}` gives one dish card. | ✗ new |
| The recipe | `GET /meals/recipe?dish=...&servings=2`: `ingredients`, `steps` and `text` (ready to show: what's at home is marked). By voice, the steps come in `details`. | ✗ new |
| "We made this" | `POST /meals/cooked {"dish": ..., "servings": ...}` first shows `uses` (what comes out of the stock) and `reply`; "Yes" sends it again with `"confirm": true`. Its `command_id` works with the Undo button. | ✗ new |
| The week's meals | `GET /meals/plan?from=YYYY-MM-DD&days=7`: one row per day and meal (`dish`, `status` planned / cooked / skipped, and `check`, the dish card against today's stock). "Plan the week": `POST /meals/plan {"days": 7, "meals": ["dinner"]}` (a few seconds) gives the plan and `to_buy`; "Add to the list" is `POST /meals/plan/shopping {"days": 7}`. Change a meal: `PATCH /meals/plan/{id} {"dish": "rajma"}` or `{"status": "skipped"}`; `DELETE` removes it. | ✗ new |

Nothing to do for the morning summary: today's planned meals, or a dinner idea for food about to
expire, are in it already.

## 14. The voice menu (two voices)

The voice menu: `GET /voices` now returns two voices, `sara` (local) and `sara-gemini-lite`
(Gemini). Build the menu from that list, don't hard-code the names: show each `description`, mark
the one with `in_use`, and grey out one that isn't `ready` (show its `problem`). Choosing one is
`PUT /settings {"voice": "<id>"}`. Both answer in the language spoken, so no language switch is
needed on screen. Spoken Hindi gets a Hindi reply, and English gets English. When Gemini can't
speak (no internet, quota used up), the local voice speaks in the same language.

## Coming later (nothing to build yet)

- **Routine planning beyond meals.** Reminders, the morning summary and meals are done (sections
  10 and 13).
- **Ordering from the apps.** This stays off until the system is secured.
