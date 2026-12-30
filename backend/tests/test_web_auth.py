"""HTTP authorization contract with in-memory test configuration and policy storage."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError

from app.api.main import create_app
from app.api.web_auth import POLICY_KEY
from app.application.runs import RequestLimitExceeded, check_request_limit
from app.config import Settings
from app.web_password import hash_password

ORIGIN = "https://campus.test"
HEADERS = {"Origin": ORIGIN, "X-Campus-Web": "1"}


@pytest.fixture(scope="module")
def hashes():
    return {f"web_{role}_hash": hash_password(f"test-only-{role}") for role in ("admin", "teacher")}


@pytest.fixture
def app(hashes):
    settings = Settings(_env_file=None, web_auth_enabled=True, web_auth_origin=ORIGIN, **hashes)
    result = create_app(settings, start_consumers=False)
    store = {}
    result.state.resources = SimpleNamespace(redis=SimpleNamespace(
        get=AsyncMock(side_effect=store.get), set=AsyncMock(side_effect=store.__setitem__),
    ))
    return result


def session(app, user=None):
    c = TestClient(app, base_url=ORIGIN, headers=HEADERS)
    if user:
        response = c.post("/auth/login", json={"username": user, "password": f"test-only-{user}"})
        assert response.status_code == 200
        assert response.json()["role"] == user
        assert "test-only" not in response.text
    return c


def test_local_compatibility():
    client = session(create_app(Settings(_env_file=None, web_auth_enabled=False)))
    assert client.get("/auth/me").json() == {"read_only": False}
    assert client.post("/auth/login", json={"username":"admin", "password":"test"}).status_code == 404


def test_auth_configuration_fails_closed(hashes):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, web_auth_enabled=True, web_auth_origin="http://campus.test", **hashes)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, web_auth_enabled=True, web_admin_hash="", web_teacher_hash="")


def test_guest_browses_and_cannot_change_world(app):
    c = session(app)
    assert c.get("/auth/me").json()["read_only"]
    assert c.get("/health/live").status_code == 200
    for url in ("/experiments", "/runs", "/runs/test/commands", "/runs/test/player-actions"):
        assert c.post(url, json={}).status_code == 401
    assert c.delete("/runs/test").status_code == 401
    assert c.get("/model-session").status_code == 401


def test_credential_and_session_lifetime(app):
    c = session(app)
    body = {"username":"admin","password":"test-only-admin"}
    assert c.post("/auth/login", json=body, headers={"Origin":"https://other.test"}).status_code == 403
    assert c.post("/auth/login", json=body, headers={"X-Campus-Gateway":"readonly"}).status_code == 403
    result = c.post("/auth/login", json=body)
    cookie = result.headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "samesite=strict", "secure", "__host-"))
    assert c.get("/auth/me").json()["role"] == "admin"
    assert c.post("/auth/logout").status_code == 200
    assert not app.state.web_auth.active
    assert c.get("/auth/me").json()["read_only"]
    assert c.post("/auth/login", json=body).status_code == 200
    for token in app.state.web_auth.active:
        app.state.web_auth.active[token] = ("admin", 0)
    assert c.get("/auth/me").json()["read_only"]


def test_policy_changes_apply_to_existing_teacher_session(app):
    teacher, admin = session(app, "teacher"), session(app, "admin")
    assert teacher.get("/auth/me").json()["teacher_policy"] == {"max_requests":0,"can_delete":False}
    new = {"max_requests":15,"can_delete":True}
    assert teacher.put("/auth/teacher-policy", json=new).status_code == 403
    assert teacher.delete("/runs/old").status_code == 403
    assert teacher.put("/experiments/old", json={}).status_code == 403
    assert teacher.put("/model-session", json={}).status_code == 403
    assert admin.put("/auth/teacher-policy", json={**new,"max_requests":-1}).status_code == 422
    assert admin.put("/auth/teacher-policy", json=new).json() == new
    assert teacher.get("/auth/me").json()["teacher_policy"] == new
    app.state.resources.redis.set.assert_awaited_once()
    assert app.state.resources.redis.set.await_args.args[0] == POLICY_KEY
    app.state.resources.redis.get.side_effect = ConnectionError("unavailable")
    assert teacher.delete("/runs/old").status_code == 503
    assert teacher.post("/auth/logout").status_code == 200


def test_invalid_login_returns_generic_message(app):
    response = session(app).post("/auth/login", json={"username":"teacher","password":"incorrect"})
    assert response.status_code == 401
    assert "incorrect" not in response.text


def test_per_run_ceiling():
    hybrid = {"simulation_mode":"hybrid", "budget":{"max_model_requests":10}}
    for limit in [0, 9]:
        with pytest.raises(RequestLimitExceeded):
            check_request_limit(hybrid, limit)
    check_request_limit(hybrid, 10)
    check_request_limit(hybrid, None)
    check_request_limit({"simulation_mode":"rule"}, 0)


def test_teacher_can_only_remove_a_shared_archive_when_permitted(app):
    from app.api.workbench import archive_service
    archive = SimpleNamespace(delete_run=AsyncMock(return_value="demo"))
    app.dependency_overrides[archive_service] = lambda: archive
    teacher, admin = session(app, "teacher"), session(app, "admin")
    for grant, expected in [(False, 403), (True, 200), (False, 403)]:
        policy = {"max_requests": 1, "can_delete": grant}
        assert admin.put("/auth/teacher-policy", json=policy).status_code == 200
        assert teacher.delete("/runs/demo").status_code == expected
    archive.delete_run.assert_awaited_once_with("demo")


def test_teacher_policy_limits_saves_without_changing_admin_access(app):
    from app.api.experiments import experiments
    from app.application.experiments import CreateExperimentResult, ExperimentView
    from datetime import datetime, timezone
    template = {"name":"demo","experiment_id":"temp","config":{
        "simulation_mode":"hybrid","budget":{"max_model_requests":12}}}
    result = CreateExperimentResult(created=True, experiment=ExperimentView(
        **template, updated_at=datetime.now(timezone.utc)))
    store = SimpleNamespace(create=AsyncMock(return_value=result))
    app.dependency_overrides[experiments] = lambda: store
    admin, teacher = session(app, "admin"), session(app, "teacher")
    assert teacher.post("/experiments", json=template).status_code == 403
    assert admin.post("/experiments", json=template).status_code == 201
    assert admin.put("/auth/teacher-policy", json={"max_requests":12,"can_delete":False}).status_code == 200
    assert teacher.post("/experiments", json=template).status_code == 201
    assert store.create.await_count == 2
