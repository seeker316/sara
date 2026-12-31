"""Voiceprints: made from kept recordings, learnt from commands, capped, moved with the person."""

import logging
from datetime import timedelta
from typing import Optional

import numpy as np
from sqlmodel import Session, col, select

from app.config import get_settings
from app.db.models import Voiceprint, VoiceSample, utcnow
from app.voiceid import engine

log = logging.getLogger("sara.voiceid")

LEARNED = ("command", "asked")  # learnt along the way: capped, oldest dropped
LEARNED_MAX = 30
PENDING_DAYS = 1  # a "who was that?" nobody answered


def to_bytes(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype="<f4").tobytes()


def from_bytes(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<f4")


def add(session: Session, vector: np.ndarray, source: str, person_id: Optional[int] = None,
        voice_sample_id: Optional[int] = None, command_id: Optional[int] = None) -> Optional[Voiceprint]:
    """Keep a print (a learnt one replaces their oldest learnt one past LEARNED_MAX). Not committed."""
    model = engine.model_name()
    if model is None or vector is None:
        return None
    row = Voiceprint(person_id=person_id, embedding=to_bytes(vector), model=model, source=source,
                     voice_sample_id=voice_sample_id, command_id=command_id)
    session.add(row)
    session.flush()
    if person_id is not None and source in LEARNED:
        learnt = session.exec(select(Voiceprint).where(Voiceprint.person_id == person_id,
                                                       col(Voiceprint.source).in_(LEARNED))
                              .order_by(col(Voiceprint.id).desc())).all()
        for old in learnt[LEARNED_MAX:]:
            session.delete(old)
        session.flush()
    return row


def of_people(session: Session) -> dict[int, list[np.ndarray]]:
    """Everyone's prints for the model in use."""
    model = engine.model_name()
    found: dict[int, list[np.ndarray]] = {}
    if model is None:
        return found
    for person_id, data in session.exec(select(Voiceprint.person_id, Voiceprint.embedding).where(
            Voiceprint.model == model, col(Voiceprint.person_id).is_not(None))).all():
        found.setdefault(person_id, []).append(from_bytes(data))
    return found


def of(session: Session, person_id: Optional[int] = None, former_id: Optional[int] = None) -> list[np.ndarray]:
    model = engine.model_name()
    if model is None:
        return []
    query = select(Voiceprint.embedding).where(Voiceprint.model == model)
    query = query.where(Voiceprint.person_id == person_id) if former_id is None else \
        query.where(Voiceprint.former_id == former_id)
    return [from_bytes(data) for data in session.exec(query).all()]


def count(session: Session, person_id: int) -> int:
    return len(of(session, person_id))


def claim(session: Session, command_id: int, person_id: int) -> int:
    """The recording SARA asked "who was that?" about is theirs. Not committed."""
    rows = session.exec(select(Voiceprint).where(Voiceprint.command_id == command_id,
                                                 col(Voiceprint.person_id).is_(None),
                                                 col(Voiceprint.former_id).is_(None))).all()
    for row in rows:
        row.person_id, row.source = person_id, "asked"
        session.add(row)
    session.flush()
    return len(rows)


def drop_unclaimed(session: Session) -> None:
    """Prints of recordings nobody said were theirs, after a day. Not committed."""
    since = utcnow() - timedelta(days=PENDING_DAYS)
    for row in session.exec(select(Voiceprint).where(col(Voiceprint.person_id).is_(None),
                                                     col(Voiceprint.former_id).is_(None),
                                                     col(Voiceprint.created_at) < since)).all():
        session.delete(row)


def of_sample(session: Session, sample: VoiceSample, audio: Optional[bytes] = None) -> Optional[Voiceprint]:
    """The print of a kept recording (read from its file when not given). Not committed."""
    if audio is None:
        try:
            audio = (get_settings().data_dir / sample.path).read_bytes()
        except OSError as exc:
            log.warning("voiceid: can't read %s: %s", sample.path, exc)
            return None
    vector = engine.embed(audio)
    if vector is None:
        return None
    row = add(session, vector, "sample", person_id=sample.person_id, voice_sample_id=sample.id)
    if row is not None and sample.former_id is not None:
        row.person_id, row.former_id = None, sample.former_id
        session.add(row)
    return row


def enrol_samples(session: Session) -> int:
    """Make prints for every kept recording that has none for the model in use (at startup, and
    after the model changes). Returns how many were made."""
    model = engine.model_name()
    if model is None:
        return 0
    have = set(session.exec(select(Voiceprint.voice_sample_id).where(
        Voiceprint.model == model, col(Voiceprint.voice_sample_id).is_not(None))).all())
    made = 0
    for sample in session.exec(select(VoiceSample).order_by(col(VoiceSample.id))).all():
        if sample.id not in have and of_sample(session, sample) is not None:
            made += 1
    drop_unclaimed(session)
    session.commit()
    if made:
        log.info("voiceid: %d voiceprints made from kept recordings (%s)", made, model)
    return made
