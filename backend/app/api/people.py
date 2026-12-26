from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.schemas import PersonCreate, PersonRead
from app.db.models import Person
from app.db.session import get_session

router = APIRouter(prefix="/people", tags=["people"])


@router.get("", response_model=list[PersonRead])
def list_people(session: Session = Depends(get_session)):
    return session.exec(select(Person).order_by(Person.name)).all()


@router.post("", response_model=PersonRead, status_code=201)
def create_person(body: PersonCreate, session: Session = Depends(get_session)):
    name = body.name.strip()
    if session.exec(select(Person).where(Person.name == name)).first():
        raise HTTPException(409, f"'{name}' already exists")
    person = Person(name=name)
    session.add(person)
    session.commit()
    session.refresh(person)
    return person
