"""Who a voiceprint sounds like: sure, unsure between a few people, or nobody known."""

import logging
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from sqlmodel import Session

from app.config import get_settings
from app.voiceid import prints

log = logging.getLogger("sara.voiceid")

TOP = 3  # a person's score: the mean of their best TOP matches
MIN_PRINTS = 2  # fewer and a person isn't compared
MAX_CANDIDATES = 3
WAIT_SECONDS = 10  # for the print, after the transcription is done


@dataclass
class VoiceMatch:
    vector: np.ndarray
    scores: dict[int, float] = field(default_factory=dict)  # person id: 0..1-ish
    person_id: Optional[int] = None  # who it sounds most like
    sure: float = 0.0  # their score
    confident: bool = False
    candidates: list[int] = field(default_factory=list)  # unsure between these (best first)


def score(vector: np.ndarray, theirs: list[np.ndarray]) -> float:
    similar = sorted((float(vector @ p) for p in theirs), reverse=True)
    return float(np.mean(similar[:TOP])) if similar else 0.0


def identify(session: Session, vector: np.ndarray) -> VoiceMatch:
    settings = get_settings()
    scores = {pid: score(vector, theirs) for pid, theirs in prints.of_people(session).items()
              if len(theirs) >= MIN_PRINTS}
    match = VoiceMatch(vector=vector, scores=scores)
    if not scores:
        return match
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best_id, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    match.person_id, match.sure = best_id, best
    match.confident = best >= settings.voiceid_sure and best - second >= settings.voiceid_margin
    if not match.confident and best >= settings.voiceid_maybe:
        match.candidates = [pid for pid, s in ranked if s >= settings.voiceid_maybe
                            and best - s <= settings.voiceid_margin][:MAX_CANDIDATES]
    log.info("voiceid: best person %s %.2f (next %.2f) %s", best_id, best, second,
             "sure" if match.confident else f"unsure {match.candidates}" if match.candidates else "unknown")
    return match


def hear(session: Session, started: Optional[Future]) -> Optional[VoiceMatch]:
    """The match for a recording whose print `listen` started; None when there's none."""
    if started is None:
        return None
    try:
        vector = started.result(timeout=WAIT_SECONDS)
    except FutureTimeout:
        log.warning("voiceid: no voiceprint within %d s", WAIT_SECONDS)
        return None
    return identify(session, vector) if vector is not None else None


def sounds_like(vector_sets: list[np.ndarray], theirs: list[np.ndarray]) -> Optional[float]:
    """How much some recordings sound like someone's prints (the mean score); None without enough."""
    if len(vector_sets) < MIN_PRINTS or len(theirs) < MIN_PRINTS:
        return None
    return float(np.mean([score(v, theirs) for v in vector_sets]))
