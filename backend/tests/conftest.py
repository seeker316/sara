import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.session import reset_engine
from helpers import copy_db


def _test_env(monkeypatch, data_dir) -> None:
    monkeypatch.setenv("SARA_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SARA_API_TOKEN", "")  # open API in tests unless a test sets one
    monkeypatch.setenv("SARA_CAMERA_URL", "")  # no real camera in tests
    monkeypatch.setenv("SARA_CAMERA_TOKEN", "")
    monkeypatch.setenv("SARA_PROFILE_CHAT", "false")  # on in test_profile_chat.py: "add Raj" just adds them elsewhere
    monkeypatch.setenv("SARA_PERSONALITY", "false")  # on in test_persona.py: plain replies elsewhere


@pytest.fixture(scope="session")
def template_db(tmp_path_factory):
    """An empty, fully migrated database, built once per run.

    Running every migration takes over ten seconds, so each test starts from a
    copy of this instead; startup then finds it up to date and moves on.
    """
    from app.main import app

    data_dir = tmp_path_factory.mktemp("template") / "data"
    with pytest.MonkeyPatch.context() as monkeypatch:
        _test_env(monkeypatch, data_dir)
        get_settings.cache_clear()
        reset_engine()
        with TestClient(app):  # startup: migrations + default stores
            pass
        reset_engine()
        get_settings.cache_clear()
    return data_dir / "database" / "sara.db"


@pytest.fixture
def client(tmp_path, monkeypatch, template_db):
    """A fresh SARA with its own empty data folder for each test."""
    _test_env(monkeypatch, tmp_path / "data")
    copy_db(template_db, tmp_path / "data")
    get_settings.cache_clear()
    reset_engine()
    from app.main import app

    with TestClient(app) as test_client:  # startup finds the copied database up to date
        yield test_client
    reset_engine()
    get_settings.cache_clear()


@pytest.fixture
def toothpaste(client):
    response = client.post("/products", json={
        "name": "Toothpaste", "brand": "Colgate", "category": "personal care",
        "barcode": "8901314010506", "base_unit": "g", "package_size": "150 g",
        "aliases": ["COLGATE STRONG TEETH 150G"],
    })
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture(autouse=True)
def no_resting_models():
    """Models resting after a used-up quota (app.ai.rest) are remembered in memory: start clean."""
    from app.ai import rest
    rest.clear()
    yield
    rest.clear()


@pytest.fixture(autouse=True)
def _no_internet_lookups(monkeypatch):
    """Weather and Wikipedia lookups (app.lookup) never reach the internet in tests: they fail
    unless a test gives them a fake web."""
    import httpx
    from app import lookup

    def refuse(request):
        raise httpx.ConnectError("no internet in tests")

    monkeypatch.setattr(lookup, "transport", httpx.MockTransport(refuse))
    lookup.clear_caches()
