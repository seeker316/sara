# Shopping apps and the cheapest way to buy: for the HMI

SARA can now say where to buy the shopping list most cheaply. It can split the list between apps, and between apps and a shop outside. All endpoints need `X-Sara-Token`, like the rest of the API.

**Nothing here places an order.** SARA only compares and advises. Ordering comes later, with the safety rules in `docs/zepto-ordering.md` on the `zepto-ordering` branch, after the security work.

## What SARA compares

| Source | Where it comes from | Exact? |
|---|---|---|
| Shopping apps | Today's prices from the apps that are switched on. Only official connections are used: Zepto and Swiggy Instamart. | Yes |
| History | Your own bills, typed purchases and noted prices, at any store, with newer prices counting more. Delivery apps without a connection (Blinkit, BigBasket) and shops ("outside") come from here. | Estimate |
| Fees | Delivery (and the amount from which it is free), packaging, handling and small-cart fees. They come from `shops.yaml`, are corrected by each bill an app shows, and fall back to the charges on your past bills. | Estimate until a bill is checked |
| Tastes | Likes, diet rules, qualities and budget styles, said or learned. See `docs/preferences.md`. | |
| Ratings | Instamart's stars, and reviews found on the web. | |

How SARA chooses:

- **Fees decide the split.** It may keep an item on one app so that order reaches free delivery, even when another app sells that item cheaper.
- **A trip outside is suggested only if it saves at least ₹50** (`outside_min_saving` in `shops.yaml`).
- **Tastes** (details in `docs/preferences.md`):
  - Something that breaks a diet rule, or that someone it's for hates, is never picked.
  - For something on the list for one person, their dislike leaves it out. For shared things, a mild dislike only counts against it.
  - Something liked wins over a slightly cheaper alternative.
  - A brand you don't usually buy counts 5% dearer.
- **Poor ratings exclude a product:** below 3.5 stars from 20 or more people.

## Screens

### 1. Plan ("Cheapest way to buy")

`POST /shops/plan` with `{}`, or with any of these fields:

```json
{"entry_ids": [3, 5], "refresh": false, "look_up_reviews": 0}
```

- `entry_ids`: only these list entries (leave it out for the whole list).
- `refresh`: ask the apps again instead of reusing prices from the last 30 minutes.
- `look_up_reviews`: look up web reviews for at most this many products you don't usually buy. Each lookup takes a few seconds and a small model call. Answers are kept for 90 days.

The answer (shortened, for three items on Zepto):

```json
{
  "groups": [{
    "place": "Zepto", "kind": "app", "app_id": "zepto",
    "items": [{
      "entry_id": 1, "label": "Amul Milk", "name": "Amul Taaza Toned Milk", "packs": 1, "pack": "1 L",
      "cost": 68.0, "unit_price": "₹68/L", "estimate": false, "substitute": false,
      "rating": null, "rating_count": null, "notes": [],
      "offer": {"app_id": "zepto", "key": "pv1", "price": 68.0, "...": "..."}
    }],
    "items_total": 208.0,
    "fees": [{"name": "Delivery Fee", "amount": 0.0, "was": 35.0},
             {"name": "Packaging Fee", "amount": 13.0, "was": null}],
    "total": 221.0, "estimate": false
  }],
  "total": 221.0, "items_total": 208.0, "fees_total": 13.0, "estimate": false,
  "missing": [],
  "alternatives": [{"label": "Everything on Zepto", "total": 221.0, "covers": 3, "of": 3}],
  "saving": 0.0, "outside_saving": 32.0, "problems": [],
  "summary": "Cheapest way: order Amul Milk, Onion and Britannia Brown Bread on Zepto, ₹221, with ₹13 in fees. Going out would save only ₹32, less than ₹50, so it's all delivered."
}
```

The top-level fields:

| Field | Meaning |
|---|---|
| `groups` | One per place (app or shop). Apps come first, then delivery apps known from bills, then shops. |
| `total`, `items_total`, `fees_total` | Totals across all groups. |
| `estimate` | True if anything in the plan is an estimate. |
| `missing` | List entries with no price anywhere. |
| `alternatives` | Everything at one place, for comparison. |
| `saving` | What the plan saves against the best single place. |
| `outside_saving` | What a trip outside saves (or would have saved). |
| `problems` | Apps that couldn't be asked, for example "Zepto: not signed in". |
| `summary` | A sentence to show or speak. |

Each group has:

| Field | Meaning |
|---|---|
| `kind` | `app` (live prices), `delivery` (a delivery app known only from bills) or `outside` (a shop or market). |
| `fees` | Each fee. `amount` 0 with a `was` value means it was waived ("FREE, was ₹35"). |
| `estimate` | True when a price or fee in this group is a guess. Show "about ₹…". |

Each item has:

| Field | Meaning |
|---|---|
| `label` | The list entry, for example "Juice (for Raj)". |
| `name`, `packs`, `pack` | What would actually be bought. |
| `substitute` | True when it's not the product or brand on the list. Show it clearly, for example "Harvest Gold instead of Britannia". |
| `notes` | Why it was picked, for example "Everyone loves Britannia Brown Bread". |
| `rating`, `rating_count` | Public stars, if known. |
| `offer.key` | The app's product id, used by the bill and choice calls below. |

Suggested layout:

- One card per group, with its total and fees.
- The summary at the top, or spoken. By voice it's "what's the cheapest way to buy the list?".
- A refresh button that sends `refresh: true`.

### 2. Check the exact bill (optional)

`POST /shops/{app_id}/bill` with the group's items:

```json
{"items": [{"key": "pv1", "packs": 1}]}
```

It fills that app's cart and returns the bill the app shows: `lines`, `items_total`, `fees`, `total`. It also returns an `estimate_note` when prices changed since the search. Nothing is ordered. The fees it shows correct SARA's estimates from then on.

- **Zepto**: the cart here is not the cart in the Zepto app on your phone.
- **Instamart**: it is the same cart, and filling it empties it. Without `"replace_app_cart": true` the call answers `409`. Ask "This replaces your Instamart cart. Go ahead?" first.
- `401` means the app needs a sign-in. `502` means the app refused or changed its answers.

### 3. Wrong product? ("Not this one")

1. `GET /shops/{app_id}/search?q=brown bread` returns the app's products (`key`, `name`, `price`, `pack`, `rating`).
2. `PUT /shops/{app_id}/choices` with `{"product_id": 3, "key": "pv9"}` saves the pick.

From then on, that app product stands for ours, whenever it comes up in the app's search.

### 4. Apps on and off

`GET /shops` lists each app with these fields:

| Field | Meaning |
|---|---|
| `enabled` | Whether SARA compares prices on it. |
| `signed_in`, `address_set` | Whether it's ready. If not, show "needs setting up on the Jetson". |
| `bill_touches_app_cart` | Whether checking a bill replaces the cart in the phone app. |
| `fees` | The fees SARA expects. |

To switch an app, send `PUT /shops/{app_id}` with `{"enabled": false}`. `null` goes back to `shops.yaml`. By voice: "use Instamart too", "stop checking Zepto".

### 5. Likes and dislikes

| Call | What it does |
|---|---|
| `GET /preferences?person_id=` | Lists them. Each has `text`, for example "Raj doesn't like Harvest Gold (too dry)". |
| `POST /preferences` | Adds one. See the body below. |
| `DELETE /preferences/{id}` | Removes one. |

The `POST /preferences` body:

```json
{"person_id": 2, "brand": "Harvest Gold", "liking": -1, "note": "too dry"}
```

- Give exactly one of `product_id`, `brand` or `category`.
- `liking`: -2 hate, -1 don't like, 1 like, 2 love.
- Leave `person_id` out for "everyone".
- A new one replaces that person's earlier one about the same thing.

By voice: "I don't like Harvest Gold bread", "Raj loves Amul butter". Voice changes can be undone with "undo".

Deleting a person deletes their likes too (`preferences_removed` in the delete answer).

Diet rules, qualities, budget styles, "how did you like it?" cards, "why this?" and the summary are described in `docs/preferences.md`.

### 6. Reviews

- `GET /reviews?product_id=` (or `?brand=&name=`) returns what is known already. It looks nothing up.
- `POST /reviews/lookup` with `{"product_id": 3}` (or `{"brand": "...", "name": "..."}`) searches the web now. It answers with `rating`, `rating_count`, `summary` and `pages` (`title`, `url`), which you can show as sources.

## Setting up an app (on the Jetson)

See "Shopping apps and the cheapest way to buy" in `backend/README.md`. In short:

1. Copy `shops.example.yaml` to `/srv/sara/config/shops.yaml`.
2. Sign in once through an SSH tunnel with `python -m app.shops.signin zepto`.
3. Put the address id in `shops.yaml`.

The sign-in stays on the Jetson.

Instamart is off at first. Its manifest says third-party app development "is not permitted at this time", so check with Swiggy before switching it on.
