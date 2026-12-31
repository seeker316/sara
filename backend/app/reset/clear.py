"""What restore defaults clears, and the week-long backup of it.

Cleared: people (and SARA's memory of deleted ones), what she knows about them, their bonds,
chats, voice recordings and reminders; preferences, diet rules, tastes and routines; stock, its history and
the shopping list; all settings (voice and models back to the defaults, her mood). Products go
back to shared, with no warning lead.

Kept (the data being collected): the training archive and uploads, what was said to SARA (names
taken off), drafts with the AI's guesses, the AI-call log, the product catalog, prices, offers,
reviews and bills. Their links to cleared rows become empty."""

import logging
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import delete, update
from sqlmodel import Session, SQLModel, func, select

from app.config import get_settings
from app.db.models import Product, Setting, VoiceCommand, utcnow

log = logging.getLogger("sara.reset")

CLEARED = ("person", "formerperson", "personfact", "voicesample", "voiceprint", "bond", "profilechat", "preference", "dietrule",
           "qualitywant", "categorystyle", "tastesignal", "tastequestion", "shopchoice", "routine", "stocklot",
           "stockevent", "shoppingitem", "reminder", "mealplan", "recipe", "setting")
BARRIER = "reset_after_command"  # Setting: undo never reaches commands from before the last reset


def _backups_dir() -> Path:
    return get_settings().database_dir / "reset-backups"


def backup(stamp: str) -> Path:
    """A copy of the database and the voice recordings, before anything is cleared."""
    settings = get_settings()
    folder = _backups_dir() / stamp
    folder.mkdir(parents=True, exist_ok=True)
    for path in (_backups_dir(), folder):
        path.chmod(0o700)
    with closing(sqlite3.connect(settings.sara_db_path)) as src, closing(sqlite3.connect(folder / "sara.db")) as dst:
        src.backup(dst)
    if settings.voice_samples_dir.exists():
        shutil.copytree(settings.voice_samples_dir, folder / "voice-samples")
    return folder


def prune_backups(now=None) -> int:
    """Delete reset backups older than SARA_RESET_BACKUP_DAYS. Returns how many."""
    root = _backups_dir()
    if not root.exists():
        return 0
    cutoff = (now or utcnow()) - timedelta(days=get_settings().reset_backup_days)
    removed = 0
    for folder in root.iterdir():
        try:
            made = datetime.fromtimestamp(folder.stat().st_mtime, tz=timezone.utc)
        except OSError:
            continue
        if folder.is_dir() and made < cutoff:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
            log.info("reset backup %s deleted (older than %s days)", folder.name, get_settings().reset_backup_days)
    return removed


def _empty_folder(path: Path) -> int:
    if not path.exists():
        return 0
    count = 0
    for child in path.iterdir():
        count += 1 if child.is_file() else sum(1 for p in child.rglob("*") if p.is_file())
        shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    return count


def restore_defaults(session: Session) -> dict:
    """Clear the household (see the module doc), after a backup. Returns what was cleared."""
    from app.commands.act import CANCELLED, PENDING
    settings = get_settings()
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    folder = backup(stamp)
    tables = {t.name: t for t in SQLModel.metadata.sorted_tables}
    counts = {name: session.exec(select(func.count()).select_from(tables[name])).one() for name in CLEARED}
    # kept rows keep no link to what goes: who said or bought it, which stock it went to
    for table in SQLModel.metadata.sorted_tables:
        if table.name in CLEARED:
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name in CLEARED:
                session.execute(update(table).where(fk.parent.is_not(None)).values({fk.parent.name: None}))
    # a question still waiting for a yes would act on what's gone
    session.execute(update(VoiceCommand).where(VoiceCommand.status == PENDING).values(status=CANCELLED))
    for table in reversed(SQLModel.metadata.sorted_tables):  # children first
        if table.name in CLEARED:
            session.execute(delete(table))
    products = session.execute(update(Product).where((Product.personal == True) | Product.lead_days.is_not(None))  # noqa: E712
                               .values(personal=False, lead_days=None)).rowcount
    last = session.exec(select(func.max(VoiceCommand.id))).one() or 0
    session.add(Setting(key=BARRIER, value=str(last)))
    session.commit()
    files = _empty_folder(settings.voice_samples_dir)
    _empty_folder(settings.speech_cache_dir)
    from app.ai import rest
    rest.clear()
    log.warning("restored defaults (backup %s): %s", folder.name,
                ", ".join(f"{n} {name}" for name, n in counts.items() if n))
    return {"people": counts["person"], "remembered_people": counts["formerperson"],
            "facts": counts["personfact"], "voice_recordings": max(files, counts["voicesample"]),
            "bonds": counts["bond"], "preferences": sum(counts[n] for n in (
                "preference", "dietrule", "qualitywant", "categorystyle", "tastesignal", "tastequestion",
                "shopchoice")), "routines": counts["routine"], "stock_lots": counts["stocklot"],
            "list_entries": counts["shoppingitem"], "reminders": counts["reminder"], "settings": counts["setting"], "products_reset": products,
            "backup": folder.name}


def undo_barrier(session: Session) -> Optional[int]:
    row = session.get(Setting, BARRIER)
    return int(row.value) if row and row.value.isdigit() else None
