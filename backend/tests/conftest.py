import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.session import reset_engine


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A fresh SARA with its own empty data folder for each test."""
    monkeypatch.setenv("SARA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SARA_API_TOKEN", "")  # open API in tests unless a test sets one
    monkeypatch.setenv("SARA_CAMERA_URL", "")  # no real camera in tests
    monkeypatch.setenv("SARA_CAMERA_TOKEN", "")
    monkeypatch.setenv("SARA_PROFILE_CHAT", "false")  # on in test_profile_chat.py: "add Raj" just adds them elsewhere
    get_settings.cache_clear()
    reset_engine()
    from app.main import app

    with TestClient(app) as test_client:  # runs startup: migrations + default stores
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
