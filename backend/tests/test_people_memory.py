"""Full names, and SARA remembering someone after their profile is deleted: "which Raj?", asking
the old one-name people for a last name, and "are you the Raj Sharma who was here before?"."""

from datetime import timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, persona_answer, use_fakes

WERE_YOU = "Wait, Raj Sharma? Are you the Raj Sharma who was here before?"
FIRST = "What do you do: work, study, something else?"


@pytest.fixture
def ai(client, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("SARA_PROFILE_CHAT", "true")
    get_settings.cache_clear()
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def text(client, said, person=None) -> dict:
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": said}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def command(client, ai, said="something", speaker=None, **action) -> dict:
    ai.command = {"actions": [act(**action)], "language": "en"}
    return text(client, said, speaker)


def db():
    from sqlmodel import Session
    from app.db.session import get_engine
    return Session(get_engine())


def raj_who_was_here(client) -> int:
    """Raj Sharma, who talked to SARA a lot (and was rude), told her he plays badminton, liked
    something, then deleted his profile."""
    from app.db.models import Bond
    raj = client.post("/people", json={"first_name": "Raj", "last_name": "Sharma"}).json()["id"]
    client.post(f"/people/{raj}/about", json={"fact": "plays badminton", "topic": "hobby"})
    client.post("/preferences", json={"person_id": raj, "brand": "Dove", "liking": 1})
    with db() as session:
        session.add(Bond(person_id=raj, warmth=-30, annoyed=20, talks=12, stance="Sharp with him until he apologises."))
        session.commit()
    gone = client.delete(f"/people/{raj}").json()
    assert gone["remembered"] and gone["facts_removed"] == 0 and gone["preferences_removed"] == 1
    return raj


def test_a_new_person_needs_a_last_name_by_voice(client, ai):
    asked = command(client, ai, "add Raj", kind="add_person", person="Raj")
    assert asked["reply"] == "What's Raj's last name?" and client.get("/people").json() == []
    ai.prompts.clear()
    added = command(client, ai, "Sharma", kind="add_person", person="Raj Sharma")
    assert 'SARA asked back: "What\'s Raj\'s last name?"' in ai.prompts[0]
    assert added["pending"] and added["reply"] == "Add Raj Sharma to the household? Say yes or no."
    text(client, "yes")
    [raj] = client.get("/people").json()
    assert (raj["name"], raj["first_name"], raj["last_name"]) == ("Raj Sharma", "Raj", "Sharma")


def test_two_people_with_one_first_name_are_told_apart(client, ai):
    for last in ("Sharma", "Kumar"):
        client.post("/people", json={"first_name": "Raj", "last_name": last})
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    asked = command(client, ai, "soap for Raj", kind="list_add", name="soap", product_id=soap, person="Raj")
    assert asked["reply"] == "Which Raj: Raj Kumar or Raj Sharma?"
    added = command(client, ai, "Raj Sharma", kind="list_add", name="soap", product_id=soap, person="Raj Sharma")
    reply = text(client, "yes")["reply"] if added["pending"] else added["reply"]
    assert reply == "Added Soap (for Raj Sharma) to the shopping list."  # the full name: there are two
    # the screen must say which Raj too
    response = client.post("/voice/text", json={"text": "list"}, headers={"X-Sara-Person": "raj"})
    assert response.status_code == 409 and "Which Raj" in response.text
    assert client.post("/voice/text", json={"text": "list"}, headers={"X-Sara-Person": "raj kumar"}).status_code == 200


def test_a_deleted_person_is_remembered_and_asked_about_on_return(client, ai):
    raj_who_was_here(client)
    with db() as session:
        from sqlmodel import select
        from app.db.models import Bond, FormerPerson, PersonFact
        [former] = session.exec(select(FormerPerson)).all()
        assert former.name == "Raj Sharma"
        assert session.exec(select(Bond).where(Bond.former_id == former.id)).one().talks == 12
        assert [f.fact for f in session.exec(select(PersonFact).where(PersonFact.former_id == former.id))] == \
            ["plays badminton"]
    assert client.get("/preferences").json() == []  # tastes still go

    raj = client.post("/people", json={"name": "raj sharma"}).json()["id"]
    chat = client.post(f"/people/{raj}/chat").json()
    assert chat["reply"] == WERE_YOU and chat["question"] == WERE_YOU  # gives nothing away about him
    welcome = client.post(f"/people/{raj}/chat/answer", json={"text": "Yes, that's me"}).json()
    assert welcome["reply"] == "I knew it! Welcome back, Raj. I remember: plays badminton."
    assert welcome["status"] == "done"
    bond = client.get(f"/people/{raj}/bond").json()
    assert (bond["warmth"], bond["talks"], bond["stance"]) == (-30, 12, "Sharp with him until he apologises.")
    assert [f["fact"] for f in client.get(f"/people/{raj}/about").json()] == ["plays badminton"]
    with db() as session:
        from app.db.models import FormerPerson
        assert session.exec(select(FormerPerson)).all() == []
    # never asked again
    assert client.post(f"/people/{raj}/chat").json()["question"] == FIRST


def test_she_says_she_remembers_them_once(client, ai, monkeypatch):
    from app.config import get_settings
    raj_who_was_here(client)
    raj = client.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    client.post(f"/people/{raj}/chat")
    client.post(f"/people/{raj}/chat/answer", json={"text": "haan"})
    monkeypatch.setenv("SARA_PERSONALITY", "true")
    get_settings.cache_clear()
    ai.persona = persona_answer("Well, well. Badminton boy is back, and I haven't forgotten the junk comment.")
    body = command(client, ai, "what's on the list", speaker="Raj Sharma", kind="ask_list")
    assert body["reply"].startswith("Well, well.")
    assert "have just come back: you remember them" in ai.persona_prompts[-1]
    assert "Sharp with him until he apologises." in ai.persona_prompts[-1]
    command(client, ai, "list again", speaker="Raj Sharma", kind="ask_list")
    assert "have just come back" not in ai.persona_prompts[-1]


def test_no_means_a_fresh_start(client, ai):
    raj_who_was_here(client)
    raj = client.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    client.post(f"/people/{raj}/chat")
    fresh = client.post(f"/people/{raj}/chat/answer", json={"text": "no, I'm new here"}).json()
    assert fresh["reply"] == f"Oh, sorry, my mistake! Nice to meet you, Raj. Let's get to know you a little. {FIRST}"
    assert fresh["question"] == FIRST
    assert client.get(f"/people/{raj}/bond").json()["talks"] == 0
    assert client.get(f"/people/{raj}/about").json() == []
    with db() as session:
        from sqlmodel import select
        from app.db.models import FormerPerson
        assert len(session.exec(select(FormerPerson)).all()) == 1  # kept, for the real one


def test_another_name_is_never_asked(client, ai):
    raj_who_was_here(client)
    kumar = client.post("/people", json={"name": "Raj Kumar"}).json()["id"]
    assert client.post(f"/people/{kumar}/chat").json()["question"] == FIRST


def test_by_voice_she_asks_right_after_adding_them(client, ai):
    raj_who_was_here(client)
    command(client, ai, "add Raj Sharma", kind="add_person", person="Raj Sharma")
    added = text(client, "yes")
    assert added["reply"] == f"Added Raj Sharma to the household. {WERE_YOU}"
    back = text(client, "haan")
    assert back["reply"] == "I knew it! Welcome back, Raj. I remember: plays badminton."
    # undoing the add later: he goes, and she still remembers him
    assert command(client, ai, "undo", kind="undo")["reply"] == "Undone: Added Raj Sharma to the household."
    assert client.get("/people").json() == []
    with db() as session:
        from sqlmodel import select
        from app.db.models import FormerPerson, PersonFact
        [former] = session.exec(select(FormerPerson)).all()
        assert [f.fact for f in session.exec(select(PersonFact).where(PersonFact.former_id == former.id))] == \
            ["plays badminton"]


def old_profile(name: str) -> int:
    """Someone added before last names were asked."""
    from app.db.models import Person
    with db() as session:
        person = Person(name=name, first_name=name)
        session.add(person)
        session.commit()
        return person.id


def test_people_without_a_last_name_are_asked_for_it_once_a_day(client, ai):
    from app.db.models import Person
    raj = old_profile("Raj")
    body = command(client, ai, "what's on the list", speaker="Raj", kind="ask_list")
    assert body["reply"] == ("The shopping list is empty. By the way, Raj, sorry, I never asked your last name, so "
                             "I don't mix you up with someone else. What is it?")
    assert text(client, "it's Sharma")["reply"] == "Raj Sharma, got it. Thanks!"
    person = client.get("/people").json()[0]
    assert (person["name"], person["last_name"]) == ("Raj Sharma", "Sharma")

    # something else instead of an answer: done as usual, and not asked again the same day
    neha = old_profile("Neha")
    command(client, ai, "list", speaker="Neha", kind="ask_list")
    assert command(client, ai, "what's on the list", speaker="Neha", kind="ask_list")["reply"] == \
        "The shopping list is empty."
    assert command(client, ai, "list", speaker="Neha", kind="ask_list")["reply"] == "The shopping list is empty."
    with db() as session:  # a day later she asks again
        row = session.get(Person, neha)
        row.name_asked_at -= timedelta(days=1)
        session.add(row)
        session.commit()
    assert "never asked your last name" in command(client, ai, "list", speaker="Neha", kind="ask_list")["reply"]
    assert raj


def test_a_last_name_that_matches_someone_remembered(client, ai):
    raj_who_was_here(client)
    old_profile("Raj")
    command(client, ai, "list", speaker="Raj", kind="ask_list")
    assert text(client, "Sharma")["reply"] == f"Raj Sharma, got it. {WERE_YOU}"
    assert text(client, "yes")["reply"] == "I knew it! Welcome back, Raj. I remember: plays badminton."


def test_a_name_already_taken_is_refused(client, ai):
    client.post("/people", json={"name": "Raj Sharma"})
    old_profile("Raj")
    command(client, ai, "list", speaker="Raj", kind="ask_list")
    assert text(client, "Sharma")["reply"] == "Hmm, there's already a Raj Sharma here. I'll ask you again another time."


def test_never_two_questions_at_once(client, ai):
    old_profile("Prateek")
    asked = command(client, ai, "add Raj", speaker="Prateek", kind="add_person", person="Raj")
    assert asked["reply"] == "What's Raj's last name?"  # not also "what's your last name, Prateek?"
    command(client, ai, "Sharma", speaker="Prateek", kind="add_person", person="Raj Sharma")
    text(client, "yes", "Prateek")
    names = {p["name"] for p in client.get("/people").json()}
    assert names == {"Prateek", "Raj Sharma"}
