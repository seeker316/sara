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

| Feature | Calls | Details | Status |
|---|---|---|---|
| Photos and bills, then a draft to check and confirm | `/drafts`, `PATCH /drafts/{id}/items/{id}`, `/confirm`, `/discard` | `README.md`, Bills | ✅ on the phone |
| Barcode scan | Pi reads it, then `GET /barcodes/{code}` | | ✅ |
| Pantry camera: live view, light, photo | the camera directly | | ✅ |
| A pantry-camera photo made into a draft | `POST /camera/draft` | `README.md` | ✗ the photo is only shown |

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
| List and add people | `GET/POST /people` | `hmi-people-and-stock.md` | ✗ by voice only ("add Raj") |
| Getting to know someone: a chat card after adding them, or a "Get to know" button | `POST /people/{id}/chat`, `.../chat/answer`, `.../chat/stop` | `README.md`, Getting to know someone | ✗ by voice it works already |
| "About": what SARA knows about them, with ✗ to delete and + to add | `GET/POST /people/{id}/about`, `DELETE /people/{id}/about/{fact_id}` | `README.md`, Getting to know someone | ✗ |
| Rename or delete someone | `PATCH`, `DELETE /people/{id}` | | **Don't add yet** |

Rename and delete wait until there is a sign-in on the screen. Deleting someone also deletes
their tastes, rules, what SARA knows about them and their kept voice recordings.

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
| SARA's voice and AI models | `GET /models` (switching is by voice for now) | `README.md` | ✗ can wait |
| AI use this week: calls and tokens | `GET /ai/usage?days=7` | `README.md` | ✗ can wait |

## Coming later (nothing to build yet)

- **SARA's personality and moods.** Replies will sound more like a character. The fields stay
  the same, so the screen only needs to show `reply` as it does now. A mood icon may be added.
- **Routine and meal planning.** SARA will know the day's plan and suggest meals. That will need
  new screens: a day view and meal options.
- **Voice recognition.** The Jetson will tell who is speaking from their voice. The person
  picker stays: SARA will use it when it isn't sure.
- **Ordering from the apps.** This stays off until the system is secured.
