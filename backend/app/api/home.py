"""SARA's home city, for the weather when no place is said ("will it rain today?")."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.db.models import Setting
from app.db.session import get_session
from app.lookup import Unavailable
from app.lookup import weather

router = APIRouter(prefix="/home", tags=["home"])


class HomeRead(BaseModel):
    place: str  # the city used for the weather, e.g. "Bengaluru"
    resolved: Optional[str]  # where that is, e.g. "Bengaluru, Karnataka, India"; None if it couldn't be checked
    source: str  # set (on the screen) or default (SARA_HOME_PLACE)


class HomeUpdate(BaseModel):
    place: str = Field(min_length=2, max_length=80, examples=["Pune"])


def _read(session: Session, place: Optional[weather.Place] = None) -> HomeRead:
    name = weather.home_place(session)
    if place is None:
        try:
            place = weather.find_place(name)
        except (weather.NotFound, Unavailable):
            place = None
    source = "set" if session.get(Setting, weather.HOME_KEY) else "default"
    return HomeRead(place=name, resolved=place.label if place else None, source=source)


@router.get("", response_model=HomeRead)
async def get_home(session: Session = Depends(get_session)):
    """The home city, used for the weather when no place is said."""
    return await run_in_threadpool(_read, session)


@router.put("", response_model=HomeRead)
async def put_home(body: HomeUpdate, session: Session = Depends(get_session)):
    """Change the home city: it is looked up first, so a misspelt one is refused (422)."""
    try:
        place = await run_in_threadpool(weather.set_home_place, session, " ".join(body.place.split()))
    except weather.NotFound as exc:
        raise HTTPException(422, f"I couldn't find a place called {body.place}") from exc
    except Unavailable as exc:
        raise HTTPException(503, "The weather service didn't answer; try again") from exc
    return _read(session, place)

