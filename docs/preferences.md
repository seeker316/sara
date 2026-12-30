# Preferences: for the HMI

SARA now knows more about what the household likes, and uses it when it plans the shopping, warns that something is running low, and answers questions. This page lists the screens you can build for it and the calls behind them. Every endpoint needs `X-Sara-Token`, like the rest of the API.

Everything here can also be done by voice. Changes made by voice can be undone with "undo".

## What SARA knows

| Kind | Example | Effect on picks |
|---|---|---|
| Likes and dislikes | "Raj doesn't like Harvest Gold", "the new toothpaste is better than the old one" | A like wins over a slightly cheaper product. A dislike makes it count dearer. A hate leaves it out. |
| Diet rules and allergies | "Raj is vegetarian", "I'm allergic to peanuts" | A product that breaks the rule is never picked. |
| Qualities | "low-sugar biscuits", "prefer organic", "no palm oil" | Only products known to have a wanted quality compete, even when they cost more. SARA says what it skipped ("I skipped Parle-G Biscuits (₹15 less): not known to be low sugar"). If none has it, everything competes and SARA says it couldn't find one. Products known to have an avoided quality are left out while another is available. |
| Budget style per kind of thing | "cheapest detergent", "best coffee" | **best:** the one you like, else the best-rated, up to twice the cheapest price. **cheapest:** likes count for little. **balanced** (the default): price, likes and ratings weighed together. |
| Learned by SARA | brands bought again and again, a brand tried once and then dropped, picks you swapped | Like a mild like or dislike. Never blocks anything. |

A few rules decide how these combine:

- **Shared items:** everyone's opinions are added up, so SARA picks what suits the whole home best. Only a hate or a diet rule leaves a product out.
- **Items for one person:** their dislike is enough to leave a product out.
- **Kinds of things:** a quality or budget style is said for a kind ("biscuits", "coffee") or a whole category ("snacks"). A kind matches products whose name has the word ("coffee" matches "Bru Instant Coffee") or whose category is it.
- **Allergies:** SARA picks a product it can't confirm is safe only when no safe one is available. It then adds the note "check the label: couldn't confirm it has no peanuts (Raj)".
- **Age:** old opinions slowly count for less. Saying something again refreshes it.

## Screens

### 1. Tastes per person

| Call | What it does |
|---|---|
| `GET /preferences?person_id=2&include_learned=true` | Lists likes and dislikes, plus what SARA learned. Show `text`. Learned rows have `learned: true` and `id: null`, and can't be deleted. |
| `POST /preferences` | Adds a like or dislike, as before. |
| `DELETE /preferences/{id}` | Removes one. |

Two optional fields in the `POST /preferences` body record a comparison:

- `replaces_product_id`: "better than this product".
- `replaces_brand`: "better than this brand".

For example:

```json
{"person_id": 2, "product_id": 7, "liking": 1, "replaces_product_id": 4}
```

The reply's `text` is then "Raj likes Colgate Toothpaste, over Pepsodent Toothpaste".

### 2. Diet rules and allergies

Show these clearly. They matter more than likes.

| Call | What it does |
|---|---|
| `GET /preferences/rules?person_id=` | Lists the rules. Each has `text`, for example "Raj: allergic to peanuts". |
| `POST /preferences/rules` | Adds one, for example `{"person_id": 2, "rule": "peanuts", "strict": true}`. |
| `DELETE /preferences/rules/{id}` | Removes one. Ask "are you sure?" first if it is `strict`. |

- `rule` can be `vegetarian`, `vegan`, `eggless`, `jain`, or an ingredient to avoid. Plain words work too: "peanuts", "no onion", "veg".
- `strict: true` means an allergy.
- Leave `person_id` out for the whole home.

### 3. Qualities and budget styles

| Call | What it does |
|---|---|
| `GET /preferences/qualities`, `POST`, `DELETE /preferences/qualities/{id}` | Qualities. The body is `{"quality": "low sugar", "want": 1, "category": "biscuits"}`; `want: -1` means avoid it. |
| `GET /preferences/styles`, `PUT /preferences/styles`, `DELETE /preferences/styles/{id}` | Budget styles. The body is `{"category": "coffee", "style": "best"}`; `style` is `cheapest`, `balanced` (the default) or `best`. |

`category` is a kind of thing ("coffee", "biscuits") or one of SARA's product categories ("snacks"). A kind matches products with that word in their name.

### 4. "How did you like it?" cards

When someone finishes the first pack of something they tried instead of their usual brand, SARA asks once how it was:

- **By voice:** SARA adds the question to its reply, for example "Marked Colgate Toothpaste as finished. How did you like the new Colgate Toothpaste?". The next thing said ("too minty") is taken as the answer.
- **On the screen:** when the pack is emptied with a tap, the question waits for you. That works with "Finished" (`POST /inventory/lots/{id}/finish`) and with "−" down to zero (`POST /inventory/products/{id}/use`). The `/use` answer has `question` set, so you can show the card straight away; otherwise it is `null`.

| Call | What it does |
|---|---|
| `GET /preferences/questions?person_id=` | Lists open questions, each with `id`, `question`, `product_name` and `person_name`. |
| `POST /preferences` with `{"question_id": 3, "liking": 2}` | Answers one. The product and person come from the question. You can add `note`. |
| `DELETE /preferences/questions/{id}` | Skips one. It won't be asked again. |

A card with four buttons works well: 😍 2, 👍 1, 👎 -1, 🤢 -2.

### 5. "Why this?" on the plan screen

`GET /shops/plan/last` returns the last plan, with one entry per list item:

- `picked`: what was chosen. Its `notes` are the reasons, for example "Raj loves Britannia (soft)", "₹4 more than Harvest Gold Brown Bread on Zepto", "rated 4.3 by 2100".
- `others`: other ways to get it: `name`, `place` and `cost`.
- `left_out`: what was not considered, and why, with `name`, `place` and `why`. For example "breaks a diet rule: vegetarian (Raj)" or "Raj hates Harvest Gold".

You could show a small "why?" under each item, with the left-out products in grey.

By voice: "why Britannia?", "why not Amul?".

### 6. Run-out alerts

`GET /alerts` items now have `suggestion`. It names a product the people it's for like more, or one they like just as much that costs less, based on past prices. For example: "Try Sensodyne Toothpaste instead (Everyone loves Sensodyne Toothpaste): ₹1,400/kg at Zepto last time." It is `null` when there's nothing better to suggest.

### 7. Summary

`GET /preferences/summary?person_id=2&max_chars=600` gives a few short lines, strongest and newest first:

```json
{"lines": ["Raj: vegetarian.", "Raj loves Britannia (soft).", "Home usually buys Amul (dairy)."],
 "text": "Raj: vegetarian.\nRaj loves Britannia (soft).\nHome usually buys Amul (dairy)."}
```

It fits a person card. By voice: "what do I like?", "what does Raj avoid?".

## Voice commands

| Say | Does |
|---|---|
| "I don't like Harvest Gold bread", "the new toothpaste is better than the old one" | Saves a like or dislike. No confirmation. |
| "Raj is vegetarian", "I'm allergic to peanuts", "no eggs for me" | Saves a diet rule. Asks for a yes first. |
| "I want low-sugar biscuits", "prefer organic" | Saves a quality. |
| "Get the cheapest detergent", "the best coffee" | Saves a budget style. |
| "Forget that I don't like Maggi" | Removes what was saved about it. Asks for a yes first. |
| "What do I like?", "Raj ko kya pasand nahi?" | Answers from what SARA knows. |
| "Why Britannia?", "Why not Amul?" | Explains the last plan. |

## Also new

`GET /ai/usage?days=7` shows how much the AI was used: calls, tokens and cost for each purpose (commands, speech, photos, trait checks, reviews) and model. This could fit on a settings screen.
