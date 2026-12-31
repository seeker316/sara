"""SARA backend entry point. Run: uvicorn app.main:app --reload  (API page at /docs)"""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app import __version__
from app.api import (ai, announcements, camera, drafts, home, intake, inventory, meals, people, predict, preferences, products, purchases,
                     reminders, reset, reviews, shopping, shops, speech, stores, voice)
from app.api.auth import require_token
from app.config import get_settings
from app.db.migrate import upgrade
from app.db.session import get_engine
from app.inventory.service import StockError
from app.inventory.units import UnitError
from app.reset.clear import prune_backups
from app.speech.base import SpeechError


def _show_sara_logs() -> None:
    """Print SARA's own messages (model, timings, actions; never what was said) next to uvicorn's."""
    log = logging.getLogger("sara")
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False


_show_sara_logs()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if not settings.api_token:
        logging.getLogger("sara").warning("SARA_API_TOKEN is not set: anyone who can reach the API can use it")
    settings.ensure_dirs()
    upgrade(settings.sara_db_path)
    prune_backups()  # restore-defaults backups older than SARA_RESET_BACKUP_DAYS
    with Session(get_engine()) as session:
        stores.seed_default_stores(session)
    threading.Thread(target=_enrol_voices, name="voiceid-enrol", daemon=True).start()
    yield


def _enrol_voices() -> None:
    """Voiceprints for kept recordings that have none (the first start, or a new speaker model)."""
    from app.voiceid import engine, prints
    if not engine.enabled():
        return
    try:
        with Session(get_engine()) as session:
            prints.enrol_samples(session)
    except Exception as exc:  # never stops SARA from starting
        logging.getLogger("sara.voiceid").warning("voiceid: enrolling kept recordings failed: %s", exc)


app = FastAPI(title="SARA backend", version=__version__, lifespan=lifespan)


@app.exception_handler(SpeechError)
async def _speech_error(_request: Request, exc: SpeechError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(UnitError)
@app.exception_handler(StockError)
async def _value_error(_request: Request, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/health", tags=["system"])
def health():
    return {"status": "ok", "version": __version__}


# Everything except /health needs the token (when one is configured).
for module in (people, stores, products, inventory, shopping, drafts, purchases, predict, camera, ai, intake,
               voice, speech, shops, preferences, reviews, reset, home, reminders, announcements, meals):
    app.include_router(module.router, dependencies=[Depends(require_token)])
