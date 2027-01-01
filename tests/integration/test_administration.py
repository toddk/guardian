import asyncio
from unittest.mock import patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from deploy.update import Deployment
from guardian.api import create_app
from guardian.api.admin import deployment
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.enroll import issue
from guardian.preferences import effective
from guardian.storage import database
from guardian.worker import schedule

ADMIN = "/api/v1/admin/"
PANEL = ADMIN + "settings"
PASSWORD = "fixture-only password"
HEADERS = {"Origin": "https://localhost", "X-Guardian-Action": "dashboard"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("GUARDIAN_ADMIN_TOKEN", raising=False)
    engine = database(tmp_path / "fixture.sqlite3")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "005")
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="https://localhost", headers=HEADERS)


async def enroll(api, code):
    return await api.post(ADMIN+"enroll", json={"code": code, "password": PASSWORD})


@pytest.mark.anyio
async def test_owner_lifecycle(store):
    app = create_app(Settings(), store)
    async with client(app) as api:
        assert (await api.get(PANEL)).status_code == 401
        code = issue(store)
        with store.begin() as db:
            db.execute(text("UPDATE administrator SET expires=0"))
        assert (await enroll(api, code)).status_code == 401
        code = issue(store)
        result = await enroll(api, code)
        assert result.status_code == 204
        for flag in ("Secure", "HttpOnly", "SameSite=strict", "__Host-guardian="):
            assert flag in result.headers["set-cookie"]
        assert (await enroll(api, code)).status_code == 401
        with pytest.raises(SystemExit):
            issue(store)
        path = "/api/v1/services"
        data = {"name": "Studio", "website": "studio.example"}
        for bad in ({"Origin": "https://foreign.example"}, {"X-Guardian-Action": ""}):
            assert (await api.post(path, json=data, headers=bad)).status_code == 403
        assert (await api.post(path, json=data)).status_code == 201
        assert (await api.patch(path+"/1", json=dict(data, name="Updated"))).status_code == 200
        assert (await api.post(path+"/1/remove")).status_code == 200
        async with client(app) as other:
            assert (await other.post(ADMIN+"login", json={"password": PASSWORD})).status_code == 204
            rotate = {"password": PASSWORD, "replacement": PASSWORD+"!"}
            assert (await api.post(ADMIN+"password", json=rotate)).status_code == 204
            assert (await other.get(PANEL)).status_code == 401
            assert (await enroll(other, issue(store, recover=True))).status_code == 204
            assert (await api.get(PANEL)).status_code == 401
            assert (await other.post(ADMIN+"logout")).status_code == 204
            assert (await other.get(PANEL)).status_code == 401


@pytest.mark.anyio
async def test_preferences_restart(store, monkeypatch):
    token = "fixture-" * 5
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", token)
    base = Settings()
    async with client(create_app(base, store)) as api:
        assert (await enroll(api, token)).status_code == 204
        for invalid in ({"mode": "live"}, {"timezone": "invalid/zone"}, {"gateway_seconds": 0}):
            assert (await api.post(PANEL, json={"revision": 0, "changes": invalid})).status_code == 422
        edit = {"revision": 0, "changes": {"appliance": "Home", "timezone": "UTC"}}
        assert (await api.post(PANEL, json=edit)).status_code == 204
        assert (await api.post(PANEL, json=edit)).status_code == 409
        edit = {"revision": 1, "changes": {"raw_days": 2}}
        assert (await api.post(PANEL, json=edit)).status_code == 401
        edit["password"] = PASSWORD
        assert (await api.post(PANEL, json=edit)).status_code == 403
        assert (await api.post(PANEL, json=dict(edit, confirm_expiry=True))).status_code == 204
        assert effective(store, base).raw_days == 2
        app = create_app(base, store)
        async with client(app) as restarted:
            restarted.cookies.update(api.cookies)
            assert (await restarted.get(PANEL)).status_code == 401
            assert (await restarted.get("/api/v1/overview")).status_code == 401
            assert (await enroll(restarted, token)).status_code == 401
            login = await restarted.post(ADMIN+"login", json={"password": PASSWORD})
            assert login.status_code == 204
            panel = await restarted.get(PANEL)
            assert panel.json()["values"]["appliance"] == "Home"
            assert panel.json()["revision"] == 2
            assert PASSWORD not in panel.text and token not in panel.text
            sessions = app.state.sessions.sessions
            key, (_, salt) = next(iter(sessions.items()))
            sessions[key] = (0, salt)
            assert (await restarted.get("/api/v1/devices")).status_code == 401
            assert (await restarted.get(ADMIN+"verify")).status_code == 401
            assert (await restarted.get(PANEL)).status_code == 401


@pytest.mark.anyio
async def test_explicit_consent(store, scope):
    base = Settings(mode="live", live=scope)
    async with client(create_app(base, store)) as api:
        assert (await enroll(api, issue(store))).status_code == 204
        edit = {"revision": 0, "changes": {"allowed_hosts": ["a.example", "b.example"],
                                          "agent_provider": "openai"}, "password": PASSWORD}
        for flag in ("authorize_network", "authorize_cloud"):
            assert (await api.post(PANEL, json=edit)).status_code == 403
            edit[flag] = True
        assert (await api.post(PANEL, json=edit)).status_code == 204
        assert effective(store, base).agent_provider == "openai"
        assert effective(store, base).live.allowed_hosts == ("a.example", "b.example")
        moved = Settings(mode="live", live=scope.model_copy(update={"interface": "eth1"}))
        assert effective(store, moved).live.allowed_hosts == scope.allowed_hosts


@pytest.mark.anyio
async def test_worker_reloads_interval(store):
    now = 0.0
    observed = []

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def collect(engine, collector, job, failures, settings):
        if job == "gateway":
            observed.append((now, settings.gateway_seconds))
            if len(observed) == 2:
                raise asyncio.CancelledError
            with store.begin() as db:
                db.execute(text("UPDATE administrator SET overrides=:raw"),
                           {"raw": '{"gateway_seconds":5}'})
        return True

    async with asyncio.TaskGroup() as tasks:
        with patch("guardian.worker.time") as clock, patch("guardian.worker.poll"), \
                patch("guardian.worker.asyncio.sleep", side_effect=sleep), \
                patch("guardian.worker.run_once", side_effect=collect):
            clock.monotonic.side_effect = lambda: now
            clock.time.return_value = 1000
            with pytest.raises(asyncio.CancelledError):
                await schedule(Settings(), store, Fixtures(), tasks)
    assert observed == [(0, 30), (10, 5)]


@pytest.mark.anyio
async def test_limit(store):
    async with client(create_app(Settings(), store)) as api:
        for _ in range(8):
            assert (await enroll(api, "invalid")).status_code == 401
        assert (await enroll(api, issue(store))).status_code == 429


def test_status_export(tmp_path):
    path = tmp_path / "status" / "status.json"
    path.parent.mkdir()
    host = Deployment(tmp_path, "example/guardian", "fixture")
    host.state["current"] = {"run": 77, "image": "private"}
    host.save()
    assert deployment(path).run == 77
    assert "private" not in path.read_text()


@pytest.mark.anyio
async def test_private_dashboard_and_proxy_guard(store):
    app = create_app(Settings(), store)
    async with client(app) as api:
        status = ADMIN+"session"
        assert (await api.get(status)).json() == {"enrolled": False, "signed_in": False}
        for route in app.routes:
            if route.path.startswith("/api/") and "GET" in route.methods and route.path != status:
                response = await api.get(route.path)
                assert response.status_code == 401, route.path
        assert (await api.get("/openapi.json")).status_code == 404
        assert (await enroll(api, issue(store))).status_code == 204
        assert (await api.get(status)).json() == {"enrolled": True, "signed_in": True}
        assert (await api.get(ADMIN+"verify")).status_code == 204
        result = await api.get("/api/v1/devices")
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert (await api.post(ADMIN+"logout")).status_code == 204
        assert (await api.get(ADMIN+"verify")).status_code == 401
        assert (await api.get("/api/v1/overview")).status_code == 401


@pytest.mark.anyio
async def test_local_investigation_consent_and_persistence(store, scope):
    base = Settings(mode="live", live=scope)
    async with client(create_app(base, store)) as api:
        assert (await enroll(api, issue(store))).status_code == 204
        changes = {"agent_provider": "ollama", "ollama_model": "qwen3:4b",
                   "ollama_host": "192.168.1.50", "agent_auto": False}
        edit = {"revision": 0, "changes": changes, "password": PASSWORD}
        for host in ("", "localhost", "http://192.168.1.50", "192.168.1.1", "192.168.1.255",
                     "192.168.2.50", "127.0.0.1", "169.254.169.254", "8.8.8.8"):
            invalid = dict(edit, changes=dict(changes, ollama_host=host))
            assert (await api.post(PANEL, json=invalid)).status_code == 422
        for model in ("", "model:cloud", "qwen3:8b-cloud", "model@ollama.com", "../test"):
            invalid = dict(edit, changes=dict(changes, ollama_model=model))
            assert (await api.post(PANEL, json=invalid)).status_code == 422
        assert (await api.post(PANEL, json=dict(edit, password=""))).status_code == 401
        denied = await api.post(PANEL, json=dict(edit, authorize_cloud=True))
        assert denied.status_code == 403 and denied.json()["error"] == "confirm_ollama"
        assert (await api.post(PANEL, json=dict(edit, authorize_ollama=True))).status_code == 204
        assert effective(store, base).ollama_host == "192.168.1.50"
        assert effective(store, base).agent_provider == "ollama"
        assert effective(store, base).ollama_model == "qwen3:4b"
        moved = Settings(mode="live", live=scope.model_copy(update={"interface": "eth1"}),
                         agent_provider="openai")
        assert effective(store, moved).agent_provider == "disabled"
        assert not effective(store, moved).ollama_host
        change = dict(edit, revision=1, changes={"agent_provider": "openai"}, authorize_ollama=True)
        assert (await api.post(PANEL, json=change)).status_code == 403
    with pytest.raises(ValueError):
        Settings(agent_provider="ollama", ollama_host="192.168.1.50")


@pytest.mark.anyio
async def test_muse_inference_consent_and_persistence(store, scope):
    base = Settings(mode="live", live=scope)
    async with client(create_app(base, store)) as api:
        assert (await enroll(api, issue(store))).status_code == 204
        changes = {"agent_provider": "muse", "muse_model": "glimmer_1_5",
                   "muse_host": "192.168.1.50", "agent_auto": False}
        edit = {"revision": 0, "changes": changes, "password": PASSWORD}
        for host in ("", "localhost", "http://192.168.1.50", "192.168.1.1",
                     "192.168.2.50", "127.0.0.1", "169.254.169.254", "8.8.8.8"):
            invalid = dict(edit, changes=dict(changes, muse_host=host))
            assert (await api.post(PANEL, json=invalid)).status_code == 422
        for model in ("", "../model", "glimmer 1.5", "muse/glimmer"):
            invalid = dict(edit, changes=dict(changes, muse_model=model))
            assert (await api.post(PANEL, json=invalid)).status_code == 422
        denied = await api.post(PANEL, json=dict(edit, authorize_ollama=True))
        assert denied.status_code == 403 and denied.json()["error"] == "confirm_muse"
        assert (await api.post(PANEL, json=dict(edit, authorize_muse=True))).status_code == 204
        config = effective(store, base)
        assert config.agent_provider == "muse"
        assert config.muse_host == "192.168.1.50" and config.muse_model == "glimmer_1_5"
        moved = Settings(mode="live", live=scope.model_copy(update={"interface": "eth1"}))
        assert effective(store, moved).agent_provider == "disabled"
        assert not effective(store, moved).muse_host
    with pytest.raises(ValueError):
        Settings(agent_provider="muse", muse_host="192.168.1.50")


@pytest.mark.anyio
async def test_restrictions_authorization_and_scope(store, scope):
    base = Settings(mode="live", live=scope)
    async with client(create_app(base, store)) as api:
        assert (await enroll(api, issue(store))).status_code == 204
        edit = {"revision": 0, "password": PASSWORD, "changes": {"restriction_control": "127.0.0.1"}}
        assert (await api.post(PANEL, json=edit)).status_code == 422
        edit["changes"]["restriction_control"] = "8.8.8.8"
        assert (await api.post(PANEL, json=edit)).status_code == 403
        edit["authorize_network"] = True
        assert (await api.post(PANEL, json=edit)).status_code == 204
        assert effective(store, base).live.restriction_control == "8.8.8.8"
        moved = Settings(mode="live", live=scope.model_copy(update={"interface": "eth1"}))
        assert not effective(store, moved).live.restriction_control
