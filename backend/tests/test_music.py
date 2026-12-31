"""Music by voice: the backend understands, the HMI (which has the player) finds and plays it."""

import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes


@pytest.fixture
def model(client):
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def tell(client, model, text, *actions, music=True) -> dict:
    model.command = {"actions": list(actions), "language": "en"}
    response = client.post("/voice/text", json={"text": text}, headers={"X-Sara-Music": "1"} if music else {})
    assert response.status_code == 200, response.text
    return response.json()


def test_play_goes_to_the_hmi(client, model):
    body = tell(client, model, "play seedhe maut playlist", act("play_music", name="Seedhe Maut", category="playlist"))
    assert body["music"] == {"do": "play", "name": "Seedhe Maut", "artist": None, "kind": "playlist", "mine": False,
                             "level": None}
    assert body["reply"] == "Okay, Seedhe Maut." and not body["pending"] and not body["listening"]


def test_artist_and_own_playlist(client, model):
    body = tell(client, model, "play Kesariya by Arijit Singh",
                act("play_music", name="Kesariya", brand="Arijit Singh", category="snacks"))
    assert (body["music"]["artist"], body["music"]["kind"]) == ("Arijit Singh", None)
    assert tell(client, model, "play my gym playlist",
                act("play_music", name="gym", category="playlist", person="me"))["music"]["mine"] is True
    assert tell(client, model, "play some music", act("play_music"))["music"]["do"] == "resume"


def test_only_an_artist_said_is_not_resume(client, model):
    """"Seedhe Maut ke gaane bajao": the model may give the artist and no name."""
    body = tell(client, model, "seedhe maut ke gaane bajao", act("play_music", brand="Seedhe Maut"))
    assert (body["music"]["do"], body["music"]["name"], body["music"]["kind"]) == ("play", "Seedhe Maut", "artist")
    assert body["music"]["artist"] is None and body["reply"] == "Okay, Seedhe Maut."


@pytest.mark.parametrize("press", ["pause", "resume", "next", "previous", "louder", "quieter"])
def test_controls(client, model, press):
    assert tell(client, model, press, act("control_music", name=press))["music"]["do"] == press


def test_volume_and_nonsense(client, model):
    assert tell(client, model, "volume 140", act("control_music", name="volume", amount=140))["music"]["level"] == 100
    body = tell(client, model, "music", act("control_music", name="dance"))
    assert body["music"] is None and body["listening"]


def test_a_device_without_a_player_is_told_no(client, model):
    for action in (act("play_music", name="Seedhe Maut"), act("control_music", name="next")):
        body = tell(client, model, "play seedhe maut", action, music=False)
        assert body["music"] is None and body["reply"] == "I can't play music from here."


def test_a_waiting_question_goes_on_waiting(client, model):
    asked = tell(client, model, "add 2 litres of milk", act("add_stock", name="milk", amount=2, unit="l"))
    assert asked["pending"]
    tell(client, model, "play seedhe maut", act("play_music", name="Seedhe Maut"))
    assert client.post(f"/voice/{asked['command_id']}/confirm").json()["status"] == "done"


def test_only_a_device_with_a_player_is_offered_music(client, model):
    from app.commands.understand import build_command_prompt
    household = {"stock": "", "products": "", "shopping": "", "people": ""}
    without, offered = (build_command_prompt("play a song", None, household, music=m) for m in (False, True))
    assert "- play_music:" not in without and "calls, music, volume," in without
    assert "- play_music:" in offered and "- control_music:" in offered and "music, volume," not in offered
