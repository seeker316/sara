# How SARA stores people, stock and the shopping list (for the HMI)

This guide explains how the Jetson backend decides whether stock is shared or belongs to one
person, how that is stored, and which fields the HMI reads and sends. Voice setup is in
[pi-voice-setup.md](pi-voice-setup.md). Sending who is speaking and showing "running low" is in
[pi-profiles.md](pi-profiles.md).

## The idea in one paragraph

Each **product** is either **shared** (the default: milk, rice) or **personal** (soap,
shampoo). That is a setting on the product, not something decided again for every sentence.
Stock of a shared product belongs to the household. Each batch of a personal product's stock
has an **owner**: the person who uses it, not necessarily who bought it. There is **one
shopping list** for the whole household, and each entry can say whose it is.

## What is stored

| Table | Fields that matter here | Meaning |
|---|---|---|
| **person** | `id`, `name` | Everyone in the household. Names are unique, ignoring case. Everything refers to people by `id`, so renaming someone changes nothing else. |
| **product** | `personal` (true/false), `lead_days` | `personal`: each person has their own stock. `lead_days`: how many days before running out to warn (empty = 3). |
| **stocklot** | `product_id`, `quantity`, `remaining`, `owner_id`, `finished_at` | One batch bought together (for example "3 soaps"). `owner_id` is set only for personal products. Empty means nobody has claimed it yet. |
| **stockevent** | `lot_id`, `kind`, `person_id` | History: purchase, use, a correction, finished. `person_id` is **who did it**, not whose it is. |
| **shoppingitem** | `name`, `product_id`, `quantity_note`, `for_id`, `added_by`, `source`, `done_at` | One line on the list. `for_id` is **whose it is** (empty = everyone). `added_by` is who added it. |
| **routine** | `product_id`, `person_id`, `per_day` | How fast something is used. `person_id` is set for one person's use of a personal product, and empty for the household. |

Two different "people" can be attached to stock and to the list:

- **whose it is**: `stocklot.owner_id` (personal products only) and `shoppingitem.for_id`.
- **who did it**: `stockevent.person_id` and `shoppingitem.added_by`. Your friend can buy
  soap for you: you are the owner, your friend did the purchase.

## How a voice command decides whose it is

The speaker is known only when the HMI sends it: `?person=<name or id>` or the header
`X-Sara-Person` on `/voice` and `/voice/text` (see [pi-profiles.md](pi-profiles.md)). Without
it, "me" and "my" can't be resolved, and SARA asks "Who is speaking?".

### Adding stock ("add a bottle of juice for me")

| The product is | Someone named ("for me", "for Raj", "Raj's") | What happens |
|---|---|---|
| personal | yes | Stored with that owner: "Added 1 pcs of Soap for Raj." |
| personal | no | If there is only one person in the household, it's theirs. Otherwise SARA asks "Whose Soap is it? Prateek or Raj?", and the next answer ("mine", "Raj's") finishes it. |
| shared | yes | SARA asks: **"Juice is shared by everyone. Should it be just yours? Say yes to keep it as yours, or no to share it."** |
| new (not in the catalog) | yes | SARA asks: **"Juice is new. Should it be just Raj's, or shared by everyone? Say yes to keep it as Raj's, or no to share it."** |
| shared or new | no | Shared stock, no question. |

The answers to that question:

- **Yes** makes the product personal and stores the stock with that owner: "Added 1 pcs of
  Juice for Prateek. Juice is personal now." From then on, juice is personal for everyone. Any
  juice already at home stays without an owner until someone says whose it is.
- **No** adds it to the shared stock: "Added 1 pcs of Juice to the shared stock." The product
  stays shared.
- **"Cancel"** (or "stop", "rehne do") changes nothing.

If the sentence already says it, there is no question: "a juice, just mine" makes it personal
straight away. Other changes in the same sentence are read out with the question ("I'll also
add 2 L of Milk.") and happen with either yes or no.

Nothing is saved until the answer comes. This question is asked even when confirmation is
turned off.

### Using it, "half left", "finished" for a personal product

- The named person's stock, if a person is named.
- Otherwise, if only one person has some, theirs.
- Otherwise, the speaker's, if the speaker has some.
- Otherwise SARA asks "Whose Dove Soap is it?".

When the person named has none but there is unclaimed stock, the unclaimed stock is used.

"Finished" ends **one piece or pack**, not the whole batch. When it is much sooner than usual,
SARA asks "Just checking: ..." before saving. When it runs out on time, it saves without asking.

### Making a product personal ("soap is personal, the one in stock is mine")

- It sets `product.personal = true`.
- If a person is said, unclaimed stock gets that owner.
- "toothpaste is shared" sets it back. The owners stay stored but are ignored while it's shared.

### The shopping list

There is one list. Each entry can be for someone (`for_id`), using the same words as for stock:

| Said | Stored as |
|---|---|
| "add juice to the list for me" | Juice, `for_id` = the speaker: shown as "Juice (for Prateek)" |
| "Raj needs shampoo" | Shampoo, `for_id` = Raj |
| "add soap to the list" (soap is personal), speaker known | Soap, for the speaker |
| "add bread to the list" | Bread, for everyone (`for_id` empty) |
| a personal product runs out | That person's entry: "Soap (for Raj)" |

- The list doesn't ask "should it be just yours?". It just records who it is for.
- A **shared** product is on the list only once, whoever it is for. Asking again answers
  "Juice (for Prateek) is already on the shopping list."
- A **personal** product can be on the list once per person: "Soap (for Prateek)" and
  "Soap (for Raj)".
- **Buying ticks entries off.** Buying a shared product ticks off its entry. Buying Raj's soap
  ticks off only "Soap (for Raj)" and any soap entry for everyone, not Prateek's.
- "What's on the list?" reads the labels: "Shopping list: Juice (for Prateek), Bread."

## What the HMI reads

`GET /inventory`: one line per product in stock.

```json
{"product_id": 5, "name": "Soap", "brand": "Dove", "remaining": 3, "remaining_display": "3 pcs",
 "personal": true,
 "owners": [{"owner_id": 1, "owner": "Prateek", "remaining": 2, "remaining_display": "2 pcs"},
            {"owner_id": 2, "owner": "Raj", "remaining": 1, "remaining_display": "1 pcs"}]}
```

- `remaining` is everyone's stock together.
- `owners` lists each person's stock, for personal products only. It's empty for shared ones.
  An owner of `null` means stock nobody has claimed yet.
- To show "Prateek 2 · Raj 1" under a personal item, read `owners`. A shared item needs no change.

`GET /people` lists `[{"id": 1, "name": "Prateek"}, ...]`.

`GET /shopping` returns the list (open items, sorted by name). `?for_id=2` shows only Raj's
entries and those for everyone. `?include_done=true` adds ticked-off ones.

```json
[{"id": 7, "product_id": 5, "name": "Dove Soap", "quantity_note": null,
  "for_id": 2, "for_name": "Raj", "label": "Dove Soap (for Raj)",
  "added_by": 1, "source": "finished", "created_at": "...", "done_at": null}]
```

- **Show `label`.** It already contains the note and whose it is: "Juice (2 L, for Prateek)".
  `name`, `quantity_note` and `for_name` are there if you want to lay them out yourself.
- `source` says how it got there: `manual` (the app or `POST /shopping`), `voice`, or
  `finished` (it ran out).

### Voice replies with an either-or question

A reply from `/voice` or `/voice/text` that waits for an answer has `"pending": true`. Most
of these are "Add 2 L of Milk? Say yes or no.", where ✓ does it and ✗ cancels. The "should it
be just yours?" question is different, because **no is an answer**. Those replies carry two
extra fields:

```json
{"reply": "Juice is shared by everyone. Should it be just yours? Say yes to keep it as yours, or no to share it.",
 "pending": true, "command_id": 42,
 "yes_means": "keep Juice as yours",
 "no_means": "add Juice to the shared stock"}
```

When `no_means` is set, show three choices:

| Button | Label (suggested) | Request |
|---|---|---|
| ✓ | `yes_means` ("Keep Juice as yours") | `POST /voice/42/confirm` |
| ✗ | `no_means` ("Add Juice to the shared stock") | `POST /voice/42/cancel` |
| Cancel | "Cancel" | `POST /voice/42/cancel?drop=true` |

When `no_means` is `null` (every other question), keep the two buttons: ✓ = confirm and
✗ = cancel. Both fields are absent or `null` on every other reply, so an HMI that ignores them
still works. Its ✗ just means "shared" for this one question.

## What the HMI sends (without voice)

| Action | Request |
|---|---|
| Add stock that belongs to someone | `POST /inventory/lots` with `{"product_id": 5, "amount": 1, "unit": "pcs", "owner_id": 2, "person_id": 1}`: `owner_id` = whose (personal products only; a shared one answers 422), `person_id` = who bought it |
| Use someone's stock | `POST /inventory/products/5/use` with `{"amount": 1, "unit": "pcs", "owner_id": 2}` (leave `owner_id` out to use anyone's) |
| Make a product personal or shared | `PATCH /products/5` with `{"personal": true}` |
| Add to the shopping list | `POST /shopping` with `{"product_id": 5, "for_id": 2, "person_id": 1}` or `{"name": "Bread", "quantity_note": "2"}`: `for_id` = whose it is (leave it out for everyone), `person_id` = who added it. Answers 201 when added, 200 with the existing entry when it's already there |
| Add a person | `POST /people` with `{"first_name": "Raj", "last_name": "Sharma"}` (both needed: 422 without the last name; 409 if the full name exists). `{"name": "Raj Sharma"}` works too |
| Rename a person | `PATCH /people/2` with `{"first_name": "Raj", "last_name": "Kumar"}` (409 if someone else has that name) |
| Delete a person | `DELETE /people/2`, or `DELETE /people/2?give_to=1` to hand their stock to someone else |

**Deleting someone** can't be undone, so ask "Delete Raj?" on the screen first. It:

- keeps their personal stock, which then belongs to nobody, or to `give_to`;
- removes their routines;
- makes their shopping-list entries everyone's;
- takes their name off the history (who bought, used or said what). The history itself stays.

It answers with what changed:

```json
{"deleted": "Raj", "stock_lots": 1, "given_to": null, "routines_removed": 1, "list_entries_for_everyone": 1}
```

Renaming and deleting people are API calls only (buttons), not voice commands. For now anyone
with the API token can make them. A login for these is planned with the security work.

The API only gains fields over time and never loses any, so an older HMI keeps working.
