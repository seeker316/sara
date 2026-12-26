"""SARA backend entry point. Run: uvicorn app.main:app --reload  (API page at /docs)"""

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app import __version__
from app.api import ai, camera, drafts, intake, inventory, people, products, purchases, shopping, stores, voice
from app.api.auth import require_token
from app.config import get_settings
from app.db.migrate import upgrade
from app.db.session import get_engine
from app.inventory.service import StockError
from app.inventory.units import UnitError


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if not settings.api_token:
        logging.getLogger("sara").warning("SARA_API_TOKEN is not set: anyone who can reach the API can use it")
    settings.ensure_dirs()
    upgrade(settings.sara_db_path)
    with Session(get_engine()) as session:
        stores.seed_default_stores(session)
    yield


app = FastAPI(title="SARA backend", version=__version__, lifespan=lifespan)


@app.exception_handler(UnitError)
@app.exception_handler(StockError)
async def _value_error(_request: Request, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/health", tags=["system"])
def health():
    return {"status": "ok", "version": __version__}


# Everything except /health needs the token (when one is configured).
for module in (people, stores, products, inventory, shopping, drafts, purchases, camera, ai, intake, voice):
    app.include_router(module.router, dependencies=[Depends(require_token)])
