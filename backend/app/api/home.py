"""SARA's home: the city for the weather when no place is said ("will it rain today?"), when the
household's morning summary is said, and the quiet hours (app.planner)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.db.models import Setting
from app.db.session import get_session
from app.lookup import Unavailable
from app.lookup import weather
from app.planner import reminders, summary

router = APIRouter(prefix="/home", tags=["home"])


class HomeRead(BaseModel):
    place: str  # the city used for the weather, e.g. "Bengaluru"
    resolved: Optional[str]  # where that is, e.g. "Bengaluru, Karnataka, India"; None if it couldn't be checked
    source: str  # set (on the screen) or default (SARA_HOME_PLACE)
    summary_at: Optional[str] = None  # "08:00": the household's morning summary; None = off
    quiet_from: Optional[str] = None  # "23:00" to quiet_until "07:00": only reminders set for then are said
    quiet_until: Optional[str] = None


_CLOCK = r"^\d{1,2}:\d{2}$"


class HomeUpdate(BaseModel):
    """Only what is given changes."""

    place: Optional[str] = Field(None, min_length=2, max_length=80, examples=["Pune"])
    summary_at: Optional[str] = Field(None, pattern=_CLOCK, examples=["08:00"], description="null = off")
    quiet_from: Optional[str] = Field(None, pattern=_CLOCK, examples=["23:00"], description="null (both) = off")
    quiet_until: Optional[str] = Field(None, pattern=_CLOCK, examples=["07:00"])


def _read(session: Session, place: Optional[weather.Place] = None) -> HomeRead:
    name = weather.home_place(session)
    if place is None:
        try:
            place = weather.find_place(name)
        except (weather.NotFound, Unavailable):
            place = None
    source = "set" if session.get(Setting, weather.HOME_KEY) else "default"
    start, end = reminders.quiet_hours(session)
    return HomeRead(place=name, resolved=place.label if place else None, source=source,
                    summary_at=summary.summary_at(session), quiet_from=start, quiet_until=end)


@router.get("", response_model=HomeRead)
async def get_home(session: Session = Depends(get_session)):
    """The home city, used for the weather when no place is said."""
    return await run_in_threadpool(_read, session)


@router.put("", response_model=HomeRead)
async def put_home(body: HomeUpdate, session: Session = Depends(get_session)):
    """Change the home city (it is looked up first, so a misspelt one is refused: 422), the time
    of the household's morning summary, or the quiet hours."""
    given = body.model_fields_set
    for key in ("summary_at", "quiet_from", "quiet_until"):
        value = getattr(body, key)
        if value is not None and (int(value.split(":")[0]) > 23 or int(value.split(":")[1]) > 59):
            raise HTTPException(422, f"{key}: not a time of day")
    if ("quiet_from" in given) != ("quiet_until" in given) or (body.quiet_from is None) != (body.quiet_until is None):
        raise HTTPException(422, "Give quiet_from and quiet_until together (both null turns quiet hours off)")
    place = None
    if body.place:
        try:
            place = await run_in_threadpool(weather.set_home_place, session, " ".join(body.place.split()))
        except weather.NotFound as exc:
            raise HTTPException(422, f"I couldn't find a place called {body.place}") from exc
        except Unavailable as exc:
            raise HTTPException(503, "The weather service didn't answer; try again") from exc
    if "summary_at" in given:
        summary.set_summary_at(session, body.summary_at)
    if "quiet_from" in given:
        reminders.set_quiet_hours(session, body.quiet_from, body.quiet_until)
    return await run_in_threadpool(_read, session, place)

