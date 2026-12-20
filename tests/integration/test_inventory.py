import time
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from guardian.api import create_app
from guardian.collectors import Check, Neighbor
from guardian.config import Settings
from guardian.storage import database, persist
from guardian.storage.devices import watches
from guardian.storage.retention import expire
from guardian.worker import build_collector, run_once

TOKEN = "x" * 40
AUTH = {"Authorization": "Bearer " + TOKEN, "Origin": "http://localhost"}
DEVICE = "/api/v1/devices/1"
ITEM = Neighbor("Unlabeled device", "eth0", "192.168.1.45", "00:11:22:33:44:55", "linux_arp",
                "bike.local", "Example manufacturer")


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path / "inventory.db")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


def client(engine, settings: Settings | None = None):
    if settings is None:
        settings = Settings()
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, engine)),
                             base_url="http://localhost")


@pytest.mark.anyio
async def test_edits_and_ip_history(store, monkeypatch, scope):
    now = time.time()
    persist(store, "inventory", now, [ITEM])
    monkeypatch.delenv("GUARDIAN_ADMIN_TOKEN", raising=False)
    async with client(store) as api:
        assert (await api.patch(DEVICE, headers=AUTH, json={"monitored": True})).status_code == 403
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    async with client(store, Settings(mode="live", live=scope)) as api:
        assert not (await api.get("/api/v1/overview")).json()["discovery"]
        assert (await api.patch(DEVICE, headers=AUTH, json={"monitored": True})).status_code == 403
        change = {"display_name": "  Exercise bike ", "label": "Home gym", "trust_status": "approved"}
        assert (await api.patch(DEVICE, json=change)).status_code == 401
        evil = {**AUTH, "Origin": "https://other.example"}
        assert (await api.patch(DEVICE, headers=evil, json=change)).status_code == 403
        for payload in ({}, {"display_name": "a\nb"}, {"display_name": " "}, {"monitored": "yes"},
                        {"trust_status": "trusted"}, {"ip": "192.168.1.23"}, {"display_name": None}):
            assert (await api.patch(DEVICE, headers=AUTH, json=payload)).status_code == 422
        for _ in range(2):
            result = await api.patch(DEVICE, headers=AUTH, json=change)
            assert result.status_code == 200
        assert (await api.patch(DEVICE+"9", headers=AUTH, json=change)).status_code == 404
        store.dispose()
        persist(store, "inventory", now+1, [replace(ITEM, ip="192.168.1.91", hostname=None)])
        detail = (await api.get(DEVICE)).json()
        assert detail["display_name"] == "Exercise bike" and detail["trust_status"] == "approved"
        assert detail["label"] == detail["changes"][0]["label"] == "Home gym"
        assert detail["hostname"] == "bike.local" and detail["vendor_hint"] == ITEM.vendor_hint
        assert len(detail["changes"]) == 1 and TOKEN not in str(detail)
        assert detail["ip"] == "192.168.1.91"
        assert detail["observations"][0]["previous_ip"] == ITEM.ip
        assert detail["observations"][1]["previous_ip"] is None
        assert (await api.get(DEVICE+"?limit=1&offset=1")).json()["observations"][0]["ip"] == ITEM.ip
        expire(store, Settings(), now + 200*86400)
        detail = (await api.get(DEVICE)).json()
        assert detail["changes"] == [] and len(detail["observations"]) == 1


@pytest.mark.anyio
async def test_end_to_end_alert_and_recovery(store, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    settings = Settings(fixture_outage=True)
    collector = build_collector(settings, store)
    async with client(store, settings) as api:
        await run_once(store, collector, "inventory")
        result = await api.patch(DEVICE, headers=AUTH, json={"monitored": True})
        assert result.status_code == 200
        # Start a new simulated sequence with a successful baseline.
        collector = build_collector(settings, store)
        for alert in [False, False, False, True, True, False]:
            await run_once(store, collector, "inventory")
            assert (await api.get(DEVICE)).json()["alert"] == alert
            assert bool((await api.get("/api/v1/overview")).json()["device_alerts"]) == alert
        incidents = (await api.get("/api/v1/incidents?state=recovered")).json()
        incident, = incidents
        assert incident["type"] == "device_reachability"
        info = (await api.get("/api/v1/incidents/" + str(incident["id"]))).json()
        assert len(info["evidence"]) == 3 and len(info["recovery"]) == 2
        assert all(sample["device_id"] == 1 for sample in info["evidence"])
        assert len((await api.get(DEVICE)).json()["checks"]) == 6


@pytest.mark.anyio
async def test_no_alert_from_absence_or_inconclusive_checks(store, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    persist(store, "inventory", time.time(), [ITEM])
    async with client(store) as api:
        await api.patch(DEVICE, headers=AUTH, json={"monitored": True})
        watch, = watches(store)
        now = time.time()
        for i, status in enumerate(["timeout"] * 4 + ["ok", "timeout", "timeout", "unknown",
                                                        "timeout", "timeout"]):
            persist(store, "inventory", now+i, [Check(watch, watch.ip, status)])
        persist(store, "inventory", now+10, [])
        assert not (await api.get(DEVICE)).json()["alert"]
        store.dispose()
        persist(store, "inventory", now+11, [Check(watch, watch.ip, "timeout")])
        assert (await api.get(DEVICE)).json()["alert"]
        await api.patch(DEVICE, headers=AUTH, json={"monitored": False})
        assert not watches(store)
        persist(store, "inventory", now+12, [Check(watch, watch.ip, "ok")])
        detail = (await api.get(DEVICE)).json()
        assert not detail["alert"] and detail["checked_at"] is None
        assert len(detail["checks"]) == 11
        assert (await api.get("/api/v1/incidents?state=recovered")).json() == []
        expire(store, Settings(), now+16*86400)
        assert (await api.get(DEVICE)).json()["checks"] == []


@pytest.mark.anyio
async def test_eight_monitors_max(store, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    persist(store, "inventory", time.time(), [replace(ITEM, mac=f"02:00:00:00:00:0{i}")
                                             for i in range(9)])
    async with client(store) as api:
        for i in range(1, 10):
            result = await api.patch(f"/api/v1/devices/{i}", headers=AUTH, json={"monitored": True})
            assert result.status_code == (200 if i <= 8 else 409)
        assert len(watches(store)) == 8


@pytest.mark.anyio
async def test_live_worker_only_monitors_selected_device(store, monkeypatch, scope):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    scope = scope.model_copy(update={"discovery": True, "monitoring": True})
    cfg = Settings(mode="live", live=scope)
    collector = build_collector(cfg, store)
    with patch("guardian.collectors.linux.source_address", return_value="192.168.1.2"), \
            patch("guardian.collectors.linux.neighbors", return_value=[ITEM]), \
            patch("guardian.collectors.live.ping") as ping:
        await run_once(store, collector, "inventory", settings=cfg)
        ping.assert_not_called()
        async with client(store, cfg) as api:
            await api.patch(DEVICE, headers=AUTH, json={"monitored": True})
            await run_once(store, collector, "inventory", settings=cfg)
            ping.assert_awaited_once()
            assert str(ping.call_args.args[2]) == ITEM.ip
            assert (await api.get(DEVICE)).json()["check_status"] == "ok"


def test_upgrade_from_003_preserves_labels_without_enabling_monitoring(store):
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = store
    command.downgrade(cfg, "003")
    with store.begin() as db:
        db.execute(text("""
            INSERT INTO devices(display_name,interface,mac,first_seen,last_seen)
            VALUES ('Old label','eth0','02:00:00:00:00:05',1,2)
        """))
    command.upgrade(cfg, "head")
    with store.connect() as db:
        assert db.execute(text("SELECT display_name,monitored FROM devices")).one() == ("Old label", 0)
