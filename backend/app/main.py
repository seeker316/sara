"""SARA backend entry point. Run: uvicorn app.main:app --reload  (API page at /docs)"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app import __version__
from app.api import ai, intake, inventory, people, products, stores
from app.config import get_settings
from app.db.migrate import upgrade
from app.db.session import get_engine
from app.inventory.service import StockError
from app.inventory.units import UnitError


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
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


for module in (people, stores, products, inventory, ai, intake):
    app.include_router(module.router)
