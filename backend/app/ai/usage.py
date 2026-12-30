"""What the AI costs: each model call is noted (AiUsage) in the caller's database session, so it
is saved with the work it was for. GET /ai/usage adds them up (with photos and bills, which
are counted on their Draft)."""

from typing import Optional

from sqlmodel import Session

from app.ai.base import Usage
from app.db.models import AiUsage


def note(session: Session, purpose: str, model_id: Optional[str], usage: Optional[Usage],
         cost_usd: Optional[float] = None, latency_ms: Optional[int] = None) -> None:
    """Not committed: it goes with the caller's next commit."""
    if not model_id or usage is None:
        return
    session.add(AiUsage(purpose=purpose, model_id=model_id, input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens, cost_usd=cost_usd, latency_ms=latency_ms))


def note_call(session: Session, purpose: str, call) -> None:
    """A ModelCall from app.ai.extract."""
    if call is not None:
        note(session, purpose, call.model_id, call.usage, call.cost_usd, call.latency_ms)
