"""Choices that can change while SARA runs: which voice speaks, and which AI model listens,
understands commands, and reads photos.

Each is, in order: what was set by voice or PUT /settings (kept in the database), else the
.env value (SARA_VOICE, SARA_COMMAND_MODEL, SARA_SPEECH_MODEL, SARA_PHOTO_MODEL), else the
default in models.yaml. Nothing needs a restart.
"""

from typing import Optional

from sqlmodel import Session

from app.ai.registry import ModelRegistry, UnknownModelError, UnknownVoiceError
from app.config import get_settings
from app.db.models import Setting, utcnow

VOICE, COMMAND_MODEL, SPEECH_MODEL, PHOTO_MODEL = "voice", "command_model", "speech_model", "photo_model"
KEYS = (VOICE, COMMAND_MODEL, SPEECH_MODEL, PHOTO_MODEL)
WHAT = {VOICE: "the voice", COMMAND_MODEL: "the model for commands", SPEECH_MODEL: "the model for listening",
        PHOTO_MODEL: "the model for photos"}


class ChoiceError(ValueError):
    pass


def stored(session: Session, key: str) -> Optional[str]:
    row = session.get(Setting, key)
    return row.value if row else None


def chosen(session: Session, key: str) -> Optional[str]:
    """The id in use (None: the models.yaml default)."""
    return stored(session, key) or getattr(get_settings(), key)


def resolved(session: Session, registry: ModelRegistry, key: str) -> str:
    """The id in use, with the default filled in."""
    value = chosen(session, key)
    if key == VOICE:
        return value or registry.default_voice_id
    return value or registry.default_id


def check(registry: ModelRegistry, key: str, value: str) -> None:
    if key not in KEYS:
        raise ChoiceError(f"Unknown setting '{key}'; known: {', '.join(KEYS)}")
    try:
        registry.voice_spec(value) if key == VOICE else registry.spec(value)
    except (UnknownModelError, UnknownVoiceError) as exc:
        raise ChoiceError(str(exc).strip("'\"")) from exc


def put_back(session: Session, key: str, value: Optional[str]) -> None:
    """Undo: the stored value as it was (no checks; it was valid then)."""
    row = session.get(Setting, key)
    if value is None:
        if row is not None:
            session.delete(row)
        return
    row = row or Setting(key=key, value=value)
    row.value, row.updated_at = value, utcnow()
    session.add(row)


def describe(session: Session, registry: ModelRegistry) -> str:
    """The voices and models that can be chosen, for the command prompt."""
    voice = registry.menu_voice(resolved(session, registry, VOICE))
    lines = ["Voices:"]
    for spec in registry.menu_voices():
        lines.append(f"- {spec.id}: {spec.description or spec.engine}" + (" (speaking now)" if spec.id == voice else ""))
    used = {key: resolved(session, registry, key) for key in (COMMAND_MODEL, SPEECH_MODEL, PHOTO_MODEL)}
    names = {COMMAND_MODEL: "commands", SPEECH_MODEL: "listening", PHOTO_MODEL: "photos"}
    lines.append("Models:")
    for spec in registry.specs():
        now = [names[k] for k, v in used.items() if v == spec.id]
        lines.append(f"- {spec.id}: {spec.description or spec.model}" + (f" (used for {', '.join(now)})" if now else ""))
    return "\n".join(lines)


def choose(session: Session, registry: ModelRegistry, key: str, value: Optional[str],
           commit: bool = True) -> Optional[str]:
    """Set a choice (None: back to the .env value or the default). Returns what it was."""
    before = stored(session, key)
    row = session.get(Setting, key)
    if value is None:
        if row is not None:
            session.delete(row)
    else:
        check(registry, key, value)
        row = row or Setting(key=key, value=value)
        row.value, row.updated_at = value, utcnow()
        session.add(row)
    if commit:
        session.commit()
    else:
        session.flush()
    return before
