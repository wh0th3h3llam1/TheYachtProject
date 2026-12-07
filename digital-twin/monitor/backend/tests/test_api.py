"""HTTP API: sessions, lockout, catalogue-only footage, input limits. Uses a runtime without models or threads."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    from eris_monitor.config import Settings
    from eris_monitor.runtime import Runtime
    from eris_monitor.api import create_app
    var = tmp_path_factory.mktemp("var")
    s = Settings(var_dir=var, database_url=f"sqlite:///{(var / 't.db').as_posix()}")
    rt = Runtime(s, commission_s=60, with_cameras=False, with_models=False)
    with TestClient(create_app(rt)) as c:
        yield c


def test_a_session_token_replaces_the_pin(client):
    r = client.post("/api/session", json={"operator": "engineer", "pin": "1357"})
    assert r.status_code == 200 and r.json()["operator"] == "engineer"
    tok = r.json()["token"]
    assert client.post("/api/hot-work", json={"token": tok, "space": "engine_room", "minutes": 30}).json()["by"] == "engineer"
    assert client.post("/api/hot-work", json={"token": "forged", "space": "engine_room"}).status_code == 401


def test_repeated_wrong_pins_lock_the_operator_out(client):
    codes = [client.post("/api/session", json={"operator": "second", "pin": f"{i:04d}"}).status_code for i in range(7)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    # even the right PIN is refused while locked
    assert client.post("/api/session", json={"operator": "second", "pin": "1111"}).status_code == 429


def test_only_catalogue_clips_can_be_played(client):
    tok = client.post("/api/session", json={"operator": "captain", "pin": "2468"}).json()["token"]
    r = client.post("/api/cameras/cam-er-1/footage", json={"token": tok, "path": "C:/Windows/win.ini"})
    assert r.status_code == 422


def test_limits_are_clamped(client):
    assert client.get("/api/alerts?limit=-1").status_code == 200
    assert len(client.get("/api/alerts?limit=-1").json()) <= 1
