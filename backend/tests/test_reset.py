"""Restore defaults: two emailed codes, then the household is cleared and the collected data kept."""

import re
from datetime import timedelta

import pytest

A, B = "asha@example.com", "ben@example.com"


@pytest.fixture
def mails(client, monkeypatch):
    """Reset set up with two approvers; emails are caught instead of sent."""
    from app.config import get_settings
    from app.reset import codes, mail
    monkeypatch.setenv("SARA_RESET_EMAILS", f"{A}, {B}")
    monkeypatch.setenv("SARA_SMTP_USER", "sara.home@example.com")
    monkeypatch.setenv("SARA_SMTP_PASSWORD", "app-password")
    get_settings.cache_clear()
    codes.clear()
    sent = []
    monkeypatch.setattr(mail, "sender", lambda msg: sent.append(
        (msg["To"], msg["Subject"], msg.get_body(("plain",)).get_content(), msg)))
    yield sent
    codes.clear()


def code_for(sent, email) -> str:
    [body] = [b for to, s, b, _ in sent if to == email and "code" in s]
    return re.search(r"Your code: (\d{6})", body).group(1)


def start(client, *emails):
    return client.post("/reset/start", json={"emails": list(emails)})


def db():
    from sqlmodel import Session
    from app.db.session import get_engine
    return Session(get_engine())


def fill_the_home(client):
    """Something in every part a reset clears, and in what it keeps."""
    from app.config import get_settings
    from app.db.models import AiUsage, Bond, Draft, FormerPerson, Purchase, Setting, VoiceCommand, VoiceSample
    raj = client.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    for done in (client.post(f"/people/{raj}/about", json={"fact": "plays badminton"}),
                 client.patch(f"/products/{soap}", json={"lead_days": 5}),
                 client.post("/inventory/lots", json={"product_id": soap, "amount": 2, "unit": "pcs", "owner_id": raj}),
                 client.post("/shopping", json={"product_id": soap, "for_id": raj}),
                 client.post("/preferences", json={"person_id": raj, "brand": "Dove", "liking": 1}),
                 client.put("/routines", json={"product_id": soap, "person_id": raj, "amount": 1, "unit": "pcs",
                                               "every_days": 30})):
        assert done.status_code in (200, 201), done.text
    settings = get_settings()
    sample = settings.voice_samples_dir / str(raj) / "a.wav"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_bytes(b"RIFF")
    archive = settings.dataset_dir / "images" / "photo.jpg"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b"\xff\xd8 a confirmed photo")
    with db() as session:
        session.add_all([Bond(person_id=raj, warmth=40, talks=9), FormerPerson(name="Old Friend", first_name="Old"),
                         VoiceSample(person_id=raj, path=f"voice-samples/{raj}/a.wav"),
                         Setting(key="sara_mood", value="happy:0.8"),
                         VoiceCommand(source="voice", text="add soap", reply="Added.", person_id=raj, actions="[]"),
                         Purchase(person_id=raj, total=50), Draft(person_id=raj),
                         AiUsage(purpose="command", model_id="gemini-flash-lite", input_tokens=10, output_tokens=2)])
        session.commit()
    return raj, soap, sample, archive


def test_not_set_up_until_both_emails_and_the_mail_account_are(client):
    info = client.get("/reset").json()
    assert info["ready"] is False and "the stock and the shopping list" in info["clears"]
    assert start(client, A, B).status_code == 503


def test_only_the_two_approvers_get_codes(client, mails):
    info = client.get("/reset").json()
    assert info["ready"] and A not in str(info) and B not in str(info)  # never shown
    for emails in ((A, "someone@else.com"), (A, A), (A,)):
        assert start(client, *emails).status_code in (403, 422)
    assert mails == []
    started = start(client, B.upper(), " " + A)  # any order, any case
    assert started.status_code == 202
    assert {m[0] for m in mails} == {A, B}
    assert code_for(mails, A) != code_for(mails, B)
    assert code_for(mails, A) not in started.text and code_for(mails, B) not in started.text


def test_one_wrong_code_clears_nothing_and_tries_run_out(client, mails):
    client.post("/people", json={"name": "Raj Sharma"})
    request = start(client, A, B).json()["request_id"]
    wrong = client.post(f"/reset/{request}/confirm", json={"codes": [code_for(mails, A), "000000"]})
    assert wrong.status_code == 403 and "4 tries left" in wrong.json()["detail"]
    assert len(client.get("/people").json()) == 1
    for _ in range(4):
        last = client.post(f"/reset/{request}/confirm", json={"codes": ["111111", "222222"]})
    assert last.status_code == 410  # the request is void now, even with the right codes
    right = [code_for(mails, A), code_for(mails, B)]
    assert client.post(f"/reset/{request}/confirm", json={"codes": right}).status_code == 410
    assert len(client.get("/people").json()) == 1


def test_codes_expire(client, mails, monkeypatch):
    from app.reset import codes
    request = start(client, A, B).json()["request_id"]
    later = codes.utcnow() + timedelta(minutes=11)
    monkeypatch.setattr(codes, "utcnow", lambda: later)
    gone = client.post(f"/reset/{request}/confirm", json={"codes": [code_for(mails, A), code_for(mails, B)]})
    assert gone.status_code == 410 and "expired" in gone.json()["detail"]


def test_too_many_requests(client, mails):
    for _ in range(3):
        assert start(client, A, B).status_code == 202
    assert start(client, A, B).status_code == 429


def test_restore_defaults_clears_the_home_and_keeps_the_collected_data(client, mails, caplog):
    from sqlmodel import func, select
    from app.config import get_settings
    from app.db.models import (AiUsage, Bond, Draft, FormerPerson, Person, PersonFact, Preference, Product, Purchase,
                               Routine, Setting, ShoppingItem, StockLot, VoiceCommand, VoiceSample)
    raj, soap, sample, archive = fill_the_home(client)
    before = archive.read_bytes()
    request = start(client, A, B).json()["request_id"]
    codes_given = [code_for(mails, B), code_for(mails, A)]
    done = client.post(f"/reset/{request}/confirm", json={"codes": codes_given})
    assert done.status_code == 200, done.text
    cleared = done.json()
    assert (cleared["people"], cleared["remembered_people"], cleared["facts"], cleared["bonds"]) == (1, 1, 1, 1)
    assert cleared["stock_lots"] == 1 and cleared["list_entries"] == 1 and cleared["preferences"] >= 1
    with db() as session:
        def count(table):
            return session.exec(select(func.count()).select_from(table)).one()
        for table in (Person, FormerPerson, PersonFact, VoiceSample, Bond, Preference, Routine, StockLot, ShoppingItem):
            assert count(table) == 0, table.__name__
        assert [s.key for s in session.exec(select(Setting))] == ["reset_after_command"]  # moods, choices gone
        # kept, without the person
        assert [c.person_id for c in session.exec(select(VoiceCommand))] == [None]
        assert [p.person_id for p in session.exec(select(Purchase))] == [None]
        assert [d.person_id for d in session.exec(select(Draft))] == [None]
        assert count(AiUsage) == 1
        product = session.get(Product, soap)
        assert (product.name, product.personal, product.lead_days) == ("Soap", False, None)
    assert not sample.exists()
    assert archive.read_bytes() == before  # the training archive is untouched
    # both approvers are told
    assert {m[0] for m in mails if m[1] == "SARA was restored to defaults"} == {A, B}
    # a copy is kept for a week
    [backup] = list((get_settings().database_dir / "reset-backups").iterdir())
    assert (backup / "sara.db").exists() and (backup / "voice-samples" / str(raj) / "a.wav").exists()
    # the request can't be used again, and the codes never reach the log
    assert client.post(f"/reset/{request}/confirm", json={"codes": codes_given}).status_code == 410
    assert not any(c in caplog.text for c in codes_given)


def test_undo_doesnt_reach_past_a_reset(client, mails):
    from app.commands.act import undo_last
    from app.db.models import VoiceCommand
    with db() as session:
        session.add(VoiceCommand(source="voice", text="add soap", reply="Added soap.", changed=True, status="done",
                                 actions="[]", changes="{}"))
        session.commit()
    request = start(client, A, B).json()["request_id"]
    client.post(f"/reset/{request}/confirm", json={"codes": [code_for(mails, A), code_for(mails, B)]})
    with db() as session:
        assert undo_last(session) == "There's nothing to undo."


def test_old_backups_are_deleted_after_a_week(client, mails):
    import os
    import time
    from app.config import get_settings
    from app.reset.clear import prune_backups
    root = get_settings().database_dir / "reset-backups"
    old, new = root / "20261201-000000", root / "20261231-000000"
    for folder in (old, new):
        folder.mkdir(parents=True)
    week_ago = time.time() - 8 * 86400
    os.utime(old, (week_ago, week_ago))
    assert prune_backups() == 1
    assert not old.exists() and new.exists()


def test_a_made_up_request_is_gone(client, mails):
    start(client, A, B)
    assert client.post("/reset/nécessaire/confirm", json={"codes": ["1", "2"]}).status_code == 410


def test_the_emails_have_the_logo_and_the_code_inside(client, mails):
    start(client, A, B)
    msg = mails[0][3]
    page = msg.get_body(("html",))
    assert code_for(mails, mails[0][0]) in page.get_content() and "cid:" in page.get_content()
    [logo] = [part for part in msg.walk() if part.get_content_type() == "image/png"]
    assert logo["Content-ID"] and logo["Content-ID"][1:-1] in page.get_content()
    assert msg["From"].startswith("SARA <")
