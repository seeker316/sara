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
| Lists | `GET/POST /shopping`, `POST /shopping/{id}/done` |
| Catalog | `/products`, `GET /barcodes/{code}`, `POST /barcodes/scan`, `/people`, `/stores` |
| AI | `GET /models`, `POST /ai/extract` (raw model output, for comparing models) |

With `SARA_API_TOKEN` set, every endpoint except `/health` needs the header `X-Sara-Token`.
Confirmed drafts also go to the training archive (`data/dataset/`); export it with
`python -m app.dataset.export dataset.jsonl`.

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
