# SARA backend

FastAPI service for grocery intake, inventory and run-out prediction.

## Run on the PC

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs to try every endpoint from the browser.
Data goes to `backend/data/` (set `SARA_DATA_DIR` to change it). That folder is not committed.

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

```bash
docker build -t sara-backend .
docker run -p 8000:8000 -v /srv/sara:/data sara-backend
```
