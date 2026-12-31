"""Replies in the language spoken: which voice says them, and the words in that language.

Spoken Hindi (or Hinglish) gets its reply in Hindi, from a Hindi voice; English stays English.
SARA's replies are written in English, so before a Hindi voice says one, the command model
puts it in Hindi, written in Devanagari (a Hindi voice can't read English letters).
"""

import json
import logging
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session

from app import choices
from app.ai.base import Provider
from app.ai.extract import prompt_template, run_structured
from app.ai.registry import ModelRegistry

log = logging.getLogger("sara.speech")

NAMES = {"hi": "Hindi", "mr": "Marathi", "bn": "Bengali", "gu": "Gujarati", "pa": "Punjabi", "ta": "Tamil",
         "te": "Telugu", "kn": "Kannada", "ml": "Malayalam", "ur": "Urdu"}
SCRIPTS = {"hi": "Devanagari", "mr": "Devanagari", "bn": "Bengali", "gu": "Gujarati", "pa": "Gurmukhi",
           "ta": "Tamil", "te": "Telugu", "kn": "Kannada", "ml": "Malayalam", "ur": "Urdu (Nastaliq)"}


def base(language: Optional[str]) -> Optional[str]:
    """The main language of a code: "hi-en" (Hinglish) and "hi-IN" are "hi"; empty is None."""
    if not language:
        return None
    return language.strip().lower().replace("_", "-").split("-")[0] or None


def _speaks(spec, language: Optional[str]) -> bool:
    return base(spec.language) == language or language in {base(code) for code in spec.languages}


def voice_for(session: Session, registry: ModelRegistry, language: Optional[str]) -> str:
    """The voice to answer in: the one chosen, unless something else was spoken that it can't
    speak and there is a ready voice for that language (spoken Hindi gets the Hindi voice, of
    the same engine when there is one: Piper's English voice hands over to Piper's Hindi one).
    A voice chosen that isn't in the menu (`menu: false`) stands for its menu voice."""
    chosen = registry.menu_voice(choices.resolved(session, registry, choices.VOICE))
    wanted = base(language)
    spec = registry.voice_spec(chosen)
    if wanted in (None, "en") or _speaks(spec, wanted):
        return chosen
    others = [v for v in registry.voice_specs() if base(v.language) == wanted]
    for other in sorted(others, key=lambda v: v.engine != spec.engine):
        if registry.speech_engine(other.id).problem() is None:
            return other.id
    return chosen


def target_of(registry: ModelRegistry, voice_id: str, spoken_in: Optional[str] = None) -> Optional[str]:
    """The language an English reply must be put in before this voice says it (None: English):
    the voice's own language, or what was spoken when the voice speaks that too (`languages`)."""
    spec = registry.voice_spec(voice_id)
    wanted = base(spoken_in)
    if wanted not in (None, "en") and wanted in {base(code) for code in spec.languages}:
        return wanted
    language = base(spec.language)
    return None if language in (None, "en") else language


def english_voice(registry: ModelRegistry) -> Optional[str]:
    return next((s.id for s in registry.voice_specs() if base(s.language) == "en"), None)


class _Said(BaseModel):
    spoken: str


_SCHEMA = {"type": "object", "properties": {"spoken": {"type": "string"}}, "required": ["spoken"],
           "additionalProperties": False}


def say_in(provider: Provider, words: str, language: str) -> str:
    """The reply in another language, ready to be spoken. Raises ProviderError or
    ExtractionFailedError when the model can't."""
    name = NAMES.get(language, language)
    prompt = (prompt_template("speak_in.md").replace("{language}", name)
              .replace("{script}", SCRIPTS.get(language, f"usual {name}")).replace("{text}", words)
              .replace("{schema}", json.dumps(_SCHEMA, separators=(",", ":"))))
    result, call = run_structured(provider, [], prompt, _SCHEMA, _Said)
    log.info("reply in %s model=%s latency_ms=%d", language, call.model_id, call.latency_ms)
    return result.spoken.strip() or words
