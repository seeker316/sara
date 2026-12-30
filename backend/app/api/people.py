"""The household. Renaming and deleting someone are open to anyone with the API token for now;
they should need a login later (planned with the rest of the security work)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, update
from sqlmodel import Session, SQLModel, col, select

from app.api.schemas import PersonCreate, PersonDeleted, PersonRead
from app.db.models import (CategoryStyle, DietRule, Person, Preference, QualityWant, Routine, ShoppingItem, StockLot,
                           TasteQuestion, TasteSignal)
from app.db.session import get_session

router = APIRouter(prefix="/people", tags=["people"])


def _get(session: Session, person_id: int) -> Person:
    person = session.get(Person, person_id)
    if person is None:
        raise HTTPException(404, "Person not found")
    return person


def _clean(name: str) -> str:
    return " ".join(name.split())


def _taken(session: Session, name: str, but: int | None = None) -> bool:
    query = select(Person).where(func.lower(Person.name) == name.lower())
    if but is not None:
        query = query.where(Person.id != but)
    return session.exec(query).first() is not None


@router.get("", response_model=list[PersonRead])
def list_people(session: Session = Depends(get_session)):
    return session.exec(select(Person).order_by(Person.name)).all()


@router.post("", response_model=PersonRead, status_code=201)
def create_person(body: PersonCreate, session: Session = Depends(get_session)):
    name = _clean(body.name)
    if _taken(session, name):
        raise HTTPException(409, f"'{name}' already exists")
    person = Person(name=name)
    session.add(person)
    session.commit()
    session.refresh(person)
    return person


@router.patch("/{person_id}", response_model=PersonRead)
def rename_person(person_id: int, body: PersonCreate, session: Session = Depends(get_session)):
    """Rename someone. Everything of theirs follows (it is stored by id, not by name)."""
    person = _get(session, person_id)
    name = _clean(body.name)
    if _taken(session, name, but=person.id):
        raise HTTPException(409, f"'{name}' already exists")
    person.name = name
    session.add(person)
    session.commit()
    session.refresh(person)
    return person


# their own rows, deleted with them
_THEIRS = ("routine", "preference", "dietrule", "qualitywant", "categorystyle", "tastesignal", "tastequestion")


@router.delete("/{person_id}", response_model=PersonDeleted)
def delete_person(person_id: int, give_to: Optional[int] = Query(None, description="Give their personal "
                                                                   "stock to this person instead of nobody"),
                  session: Session = Depends(get_session)):
    """Remove someone from the household. Their personal stock stays, belonging to nobody (say or
    set whose it is) or to `give_to`; their routines, likes, diet rules and what SARA learned about them go, their shopping-list entries become
    everyone's, and their name is taken off the history (who bought, used or said what). Can't be
    undone."""
    person = _get(session, person_id)
    if give_to is not None and (give_to == person.id or session.get(Person, give_to) is None):
        raise HTTPException(422, "give_to must be someone else in the household")
    stock = session.exec(select(func.count()).select_from(StockLot).where(
        StockLot.owner_id == person.id, col(StockLot.finished_at).is_(None))).one()
    routines = session.exec(select(Routine).where(Routine.person_id == person.id)).all()
    entries = session.exec(select(func.count()).select_from(ShoppingItem).where(
        ShoppingItem.for_id == person.id, col(ShoppingItem.done_at).is_(None))).one()
    preferences = session.exec(select(Preference).where(Preference.person_id == person.id)).all()
    tastes = [row for table in (DietRule, QualityWant, CategoryStyle, TasteSignal, TasteQuestion)
              for row in session.exec(select(table).where(table.person_id == person.id)).all()]
    gone = {p.id for p in preferences}
    for question in session.exec(select(TasteQuestion)).all():
        if question.preference_id in gone:
            question.preference_id = None  # answered with a preference that goes now
            session.add(question)
    session.flush()
    for row in [*routines, *tastes, *preferences]:
        session.delete(row)
    if give_to is not None:
        session.execute(update(StockLot).where(StockLot.owner_id == person.id).values(owner_id=give_to))
    session.flush()
    # every other reference to them (owner, who did it, whose it is) becomes empty
    for table in SQLModel.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table.name == "person" and table.name not in _THEIRS:
                session.execute(update(table).where(fk.parent == person.id).values({fk.parent.name: None}))
    heir = session.get(Person, give_to) if give_to is not None else None
    deleted = PersonDeleted(deleted=person.name, stock_lots=stock, given_to=heir.name if heir else None,
                            routines_removed=len(routines),
                            preferences_removed=len(preferences) + len(tastes) - sum(isinstance(t, (TasteSignal,
                                                                                   TasteQuestion)) for t in tastes),
                            list_entries_for_everyone=entries)
    session.delete(person)
    session.commit()
    return deleted
