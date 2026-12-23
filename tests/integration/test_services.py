import json
import time
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from guardian.agent.queue import claim, enqueue
from guardian.agent.schema import Decision, Denied
from guardian.agent.tools import Dispatcher
from guardian.api import create_app
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.services import Monitor, Reading, parse, sample
from guardian.storage import database
from guardian.storage.retention import expire
from guardian.storage.services import poll, save
from guardian.worker import run_once

TOKEN = "synthetic-" * 4
AUTH = {"Authorization": "Bearer " + TOKEN, "Origin": "http://localhost"}
CONFIG = {"name": "Private Studio", "website": "studio.example", "status_host": "reports.example"}
PATH = "/api/v1/services"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    engine = database(tmp_path / "fixture.sqlite3")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "004")
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


def client(engine, settings):
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, engine)),
                             base_url="http://localhost")


@pytest.mark.anyio
async def test_service_lifecycle(store):
    settings = Settings(fixture_outage=True, agent_provider="fake")
    await run_once(store, Fixtures(), "inventory")
    cfg = dict(CONFIG, devices=[1, 2])
    async with client(store, settings) as api:
        assert (await api.post(PATH, json=cfg)).status_code == 401
        evil = {**AUTH, "Origin": "https://foreign.example"}
        assert (await api.post(PATH, json=cfg, headers=evil)).status_code == 403
        assert (await api.post(PATH, json=dict(cfg, devices=[99]), headers=AUTH)).status_code == 422
        assert (await api.post(PATH, json=cfg, headers=AUTH)).status_code == 201
        fake = AsyncMock()
        await poll(store, settings, fake)
        fake.assert_not_called()
        store.dispose()
        service, = (await api.get(PATH)).json()
        assert [r["status"] for r in service["latest"]] == ["reachable", "partial_outage"]
        assert service["opened"]
        incident = (await api.get("/api/v1/incidents/" + str(service["opened"]))).json()
        assert incident["evidence"][0]["status"] == "partial_outage"
        report = (await api.get("/api/v1/devices/1/diagnostics")).json()
        assert any(e["source"] == "service" for e in report["evidence"])
        assert "linked service" in report["next_steps"][0]
        assert not any(e["source"] == "service" for e in
                       (await api.get("/api/v1/devices/3/diagnostics")).json()["evidence"])
        with store.begin() as db:
            enqueue(db, service["opened"], "fake", time.time())
        tools = Dispatcher(store, settings, claim(store, settings, "fake", time.time()))

        async def call(name, target=None, device=None):
            await tools.dispatch(Decision(tool=name, target=target, device_id=device, findings=None))

        with pytest.raises(Denied):
            await call("get_service_status", "studio.example")
        await call("get_monitored_services")
        await call("get_device_inventory")
        await call("get_device_services", device=1)
        for tool in ("get_service_history", "get_service_status", "get_service_incidents"):
            await call(tool, "service-1")
            assert tools.results[-1]["records"]
        sanitized = json.dumps(tools.context())
        assert "Private Studio" not in sanitized and ".example" not in sanitized
        assert (await api.patch(PATH+"/1", json=dict(cfg, devices=[2]), headers=AUTH)).status_code == 200
        assert (await api.post(PATH+"/1/remove")).status_code == 401
        assert (await api.post(PATH+"/1/remove", headers=AUTH)).status_code == 200
        assert not (await api.get(PATH)).json()
        assert not (await api.get(PATH+"/1/history")).json()
        changes = (await api.get(PATH+"/changes")).json()
        assert [r["action"] for r in changes] == ["remove", "edit", "create"]
        assert TOKEN not in str(changes)
        expire(store, settings, time.time()+200*86400)
        assert not (await api.get(PATH+"/changes")).json()


@pytest.mark.anyio
async def test_recovery_backoff_unknown_and_edit_fence(store, scope):
    settings = Settings(mode="live", live=scope)
    async with client(store, settings) as api:
        cfg = {"name": "App", "status_host": "status.example"}
        assert (await api.post(PATH, headers=AUTH, json=cfg)).status_code == 403
        auth = {**AUTH, "X-Guardian-Authorize": "monitor"}
        assert (await api.post(PATH, headers=auth, json=cfg)).status_code == 201
        failing = AsyncMock(side_effect=RuntimeError("secret"))
        await poll(store, settings, failing)
        await poll(store, settings, failing)
        failing.assert_awaited_once()
        s, = (await api.get(PATH)).json()
        assert s["latest"][0]["status"] == "unknown" and "secret" not in str(s)
        assert s["opened"] is None
        with store.connect() as db:
            row = db.execute(text("SELECT * FROM services")).one()
            assert row.due - time.time() > 550
        for i, state in enumerate(["degraded", "degraded", "operational", "unknown",
                                   "operational", "operational"]):
            reading = Reading(source="statuspage", status=state, detail="test")
            save(store, 1, row.changed, Monitor(**cfg), [reading], time.time()+i)
            s, = (await api.get(PATH)).json()
            assert bool(s["opened"]) == (i < 5)
        assert s["recovered"] == 1
        assert len((await api.get(PATH+"/1/history?limit=2&offset=1")).json()) == 2
        assert (await api.patch(PATH+"/1", headers=auth, json=CONFIG)).status_code == 200
        save(store, 1, row.changed, Monitor(**cfg), [reading], time.time())
        assert (await api.get(PATH+"/1/history")).json() == []


@pytest.mark.parametrize("bad", ["127.0.0.1", "host.local", "https://example.com", "a.com/",
                                 "a.b:443", "a@host.example", "169.254.169.254", "a.b?x"])
def test_no_urls_or_local_targets(bad):
    with pytest.raises(ValueError):
        Monitor(name="test", website=bad)
    with pytest.raises(ValueError):
        Monitor(name="test", status_host=bad)


@pytest.mark.anyio
async def test_pinned_https_and_mixed_dns(scope, monkeypatch):
    settings = Settings(mode="live", live=scope)
    config = Monitor(**CONFIG)
    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://example.invalid/"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with patch("guardian.services.linux.source_address", return_value="192.168.1.4"), \
            patch("guardian.services.resolve", return_value=[IPv4Address("8.8.8.8")]) as lookup:
        result = await sample(config, "website", settings)
        assert result.code == 302 and result.status == "reachable"
        req, = calls
        assert req.method == "HEAD" and str(req.url) == "https://8.8.8.8/"
        assert req.headers["Host"] == config.website
        assert req.extensions["sni_hostname"] == config.website
        lookup.return_value.append(IPv4Address("10.0.0.1"))
        assert (await sample(config, "website", settings)).status == "unknown"
        assert len(calls) == 1


def test_provider_formats():
    data = {"status": {"indicator": "major"}, "incidents": [{"name": "Login"}]}
    item = parse("statuspage", json.dumps(data).encode())
    assert item.status == "partial_outage" and item.detail == "Login"
    assert parse("isdown", b'{"data":{"attributes":{"status":"major"}}}').status == "major_outage"
    rss = parse("rss", b"<rss><channel><item><title>Fixed</title></item></channel></rss>")
    assert rss.status == "unknown" and "Fixed" in rss.detail
    assert "Notice" in parse("atom", b"<feed><entry><title>Notice</title></entry></feed>").detail
    with pytest.raises(ValueError):
        parse("rss", b"<!DOCTYPE rss><rss/>")


@pytest.mark.anyio
async def test_website_threshold_staleness_and_retention(store):
    settings = Settings()
    async with client(store, settings) as api:
        config = Monitor(name="Website", website="studio.example")
        assert (await api.post(PATH, headers=AUTH, json=config.model_dump())).status_code == 201
        with store.connect() as db:
            changed = db.scalar(text("SELECT changed FROM services"))
        for i in range(4):
            save(store, 1, changed, config, [
                Reading(source="website", status="failed", detail="DNS · timeout")
            ], time.time()+i)
            item, = (await api.get(PATH)).json()
            assert bool(item["opened"]) == (i >= 2)
        incident, = (await api.get("/api/v1/incidents")).json()
        assert incident["confidence"] == "low"
        with store.begin() as db:
            db.execute(text("UPDATE service_checks SET checked=checked-800"))
        assert (await api.get(PATH)).json()[0]["latest"][0]["status"] == "stale"
        expire(store, settings, time.time()+16*86400)
        assert not (await api.get(PATH+"/1/history")).json()
        assert (await api.get(PATH)).json()[0]["opened"] == incident["id"]


@pytest.mark.anyio
async def test_fixed_feed_paths_and_secret_isolation(scope, monkeypatch):
    settings = Settings(mode="live", live=scope)
    monkeypatch.setenv("GUARDIAN_ISDOWN_KEY", "synthetic-secret")
    calls = []

    async def send(self, request):
        calls.append(request)
        body = (b'{"data":{"attributes":{"status":"ok"}}}' if len(calls) == 1
                else b"x"*262145)
        return httpx.Response(200, stream=httpx.ByteStream(body))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with patch("guardian.services.linux.source_address", return_value="192.168.1.4"), \
            patch("guardian.services.resolve", return_value=[IPv4Address("8.8.8.8")]):
        config = Monitor(name="Example", provider="isdown", status_host="example")
        result = await sample(config, "isdown", settings)
        assert result.status == "operational" and "synthetic-secret" not in result.model_dump_json()
        assert calls[0].headers["host"] == "isdown.app"
        assert calls[0].headers["authorization"] == "Bearer synthetic-secret"
        assert calls[0].url.path == "/api/v2/services/example"
        report = await sample(Monitor(**CONFIG), "statuspage", settings)
        assert report.status == "unknown" and calls[1].url.path == "/api/v2/summary.json"
        assert "authorization" not in calls[1].headers


@pytest.mark.anyio
async def test_device_link_timing_preserves_existing_checks(store):
    settings = Settings(fixture_outage=True)
    await run_once(store, Fixtures(), "inventory")
    async with client(store, settings) as api:
        assert (await api.post(PATH, json=dict(CONFIG, devices=[1]), headers=AUTH)).status_code == 201
        await poll(store, settings, AsyncMock())
        with store.connect() as db:
            original = db.execute(text("SELECT changed,due,failures FROM services")).one()
        before_link = time.time()
        device = "/api/v1/devices/2"
        result = await api.patch(device, headers=AUTH, json={"link_services": [1]})
        assert result.status_code == 200 and result.json()["service_ids"] == [1]
        with store.connect() as db:
            assert db.execute(text("SELECT changed,due,failures FROM services")).one() == original
        with patch("guardian.api.investigations.time.time", return_value=before_link):
            for number, expected in ((1, True), (2, False)):
                report = (await api.get(f"/api/v1/devices/{number}/diagnostics")).json()
                assert any(e["source"] == "service" for e in report["evidence"]) is expected
        current = (await api.get(device+"/diagnostics")).json()
        assert any(e["source"] == "service" for e in current["evidence"])
        assert (await api.get(PATH)).json()[0]["devices"] == [1, 2]
        assert len((await api.get(PATH+"/1/history")).json()) == 2


@pytest.mark.anyio
async def test_linked_device_search_data_tracks_inventory(store):
    fixtures = Fixtures()
    await run_once(store, fixtures, "inventory")
    async with client(store, Settings()) as api:
        created = await api.post(PATH, json=dict(CONFIG, devices=[2]), headers=AUTH)
        assert created.status_code == 201
        service, = (await api.get(PATH)).json()
        device, = service["linked_devices"]
        assert device["id"] == 2 and device["ip"] == "192.0.2.11"
        await run_once(store, fixtures, "inventory")
        edit = await api.patch("/api/v1/devices/2", headers=AUTH, json={
            "display_name": "Gym speaker", "label": "Upstairs", "category": "Audio",
            "trust_status": "unknown", "monitored": False,
        })
        assert edit.is_success
        store.dispose()
        service, = (await api.get(PATH)).json()
        assert service["linked_devices"] == [{
            "id": 2, "display_name": "Gym speaker", "label": "Upstairs", "category": "Audio",
            "hostname": "kitchen-speaker.local", "ip": "192.0.2.42", "mac": "02:00:00:00:00:11",
        }]
        assert "linked_devices" not in (await api.get(PATH + "/changes")).json()[0]["config"]
        updated = await api.patch(PATH + "/1", json=dict(CONFIG, devices=[]), headers=AUTH)
        assert updated.is_success
        service, = (await api.get(PATH)).json()
        assert service["linked_devices"] == []
