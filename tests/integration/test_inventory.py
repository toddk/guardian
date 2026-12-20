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


INVENTORY = "/api/v1/devices/inventory"
SERVICES = "/api/v1/services"


@pytest.mark.anyio
async def test_inventory_search_and_links_follow_interface_and_mac(store, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    now = time.time()
    persist(store, "inventory", now, [ITEM])
    async with client(store) as api:
        for name in ("Studio", "Radio"):
            created = await api.post(SERVICES, headers=AUTH,
                                     json={"name": name, "website": name.lower()+".example"})
            assert created.status_code == 201
        change = {"display_name": "Bike", "category": " Fitness ", "label": "Basement",
                  "trust_status": "approved", "monitored": True, "link_services": [1, 2]}
        assert (await api.patch(DEVICE, json=change)).status_code == 401
        for _ in range(2):
            saved = await api.patch(DEVICE, json=change, headers=AUTH)
            assert saved.status_code == 200
            assert saved.json()["service_ids"] == [1, 2]
        assert len((await api.get(SERVICES + "/changes")).json()) == 4
    store.dispose()
    persist(store, "inventory", now+10, [
        replace(ITEM, ip="192.168.1.91"),
        replace(ITEM, mac="00:11:22:33:44:77", hostname=None),
        replace(ITEM, interface="eth1", ip="192.168.1.81", hostname=None),
    ])
    async with client(store) as api:
        all_rows = (await api.get(INVENTORY)).json()
        assert all_rows["total"] == 3 and all_rows["categories"] == ["Fitness"]
        assert {s["name"] for s in all_rows["services"]} == {"Studio", "Radio"}
        for d in all_rows["items"][1:]:
            assert not d["category"] and not d["service_ids"] and not d["monitored"]
        for query in ["BASEMENT", "bike.local", "192.168.1.91", "studio", "fitness"]:
            result = (await api.get(INVENTORY, params={"q": query})).json()
            assert [d["id"] for d in result["items"]] == [1]
        for query in ["00-11-22-33-44-55", "001122334455", "0011.2233.4455", ITEM.ip]:
            result = (await api.get(INVENTORY, params={"q": query})).json()
            assert result["total"] == 2 and result["items"][0]["id"] == 1
        filters = {"q": ITEM.ip, "category": "fitness", "trust": "approved",
                   "monitored": True, "service": 2}
        result = (await api.get(INVENTORY, params=filters)).json()
        assert result["address_query"] == ITEM.ip
        assert result["total"] == 1 and result["items"][0]["ip"] == "192.168.1.91"
        assert (await api.get(INVENTORY+"?q=192.168.1.9")).json()["total"] == 0
        assert (await api.get(INVENTORY+"?category=")).json()["total"] == 2
        detail = (await api.get(DEVICE)).json()
        assert detail["changes"][0]["category"] == "Fitness" and len(detail["changes"]) == 1
        assert detail["observations"][0]["previous_ip"] == ITEM.ip
        assert watches(store)[0].ip == "192.168.1.91"
        assert (await api.get(SERVICES)).json()[0]["devices"] == [1]
        saved = await api.patch(DEVICE, json={"unlink_services": [1], "category": ""}, headers=AUTH)
        assert saved.json()["service_ids"] == [2] and saved.json()["category"] == ""
        assert (await api.get(SERVICES)).json()[0]["devices"] == []
        assert (await api.get(INVENTORY+"?service=1")).json()["total"] == 0
        assert (await api.post(SERVICES+"/2/remove", headers=AUTH)).status_code == 200
        assert (await api.get(DEVICE)).json()["service_ids"] == []


@pytest.mark.anyio
async def test_inventory_pagination_and_atomic_edits(store, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    persist(store, "inventory", time.time(), [
        replace(ITEM, mac=f"02:11:22:33:44:{i:02x}", ip=f"192.168.1.{i}", name=f"Tablet {i}")
        for i in range(1, 35)
    ])
    async with client(store) as api:
        page = (await api.get(INVENTORY+"?limit=20&offset=20&q=tablet")).json()
        assert page["total"] == 34 and len(page["items"]) == 14
        assert (await api.get(INVENTORY+"?q=Tablet%2034")).json()["items"][0]["id"] == 34
        assert (await api.get(INVENTORY, params={"q": "%"})).json()["total"] == 0
        assert (await api.get(INVENTORY, params={"q": "a"*101})).status_code == 422
        for change in ({"category": "x"*41}, {"category": "a\nb"}, {"category": None},
                       {"link_services": [1, 1]}, {"unlink_services": [True]},
                       {"link_services": [1], "unlink_services": [1]}, {"mac": ITEM.mac}):
            assert (await api.patch(DEVICE, json=change, headers=AUTH)).status_code == 422
        for name, devices in [("Free", [2]), ("Full", list(range(2, 34)))]:
            assert (await api.post(SERVICES, headers=AUTH, json={
                "name": name, "website": "studio.example", "devices": devices,
            })).status_code == 201
        for unknown_or_full in [99, 2]:
            edit = {"category": "Tablet", "link_services": [1, unknown_or_full]}
            assert (await api.patch(DEVICE, headers=AUTH, json=edit)).status_code == 409
            detail = (await api.get(DEVICE)).json()
            assert not detail["category"] and not detail["changes"] and not detail["service_ids"]
            assert (await api.get(SERVICES)).json()[0]["devices"] == [2]
            assert len((await api.get(SERVICES+"/changes")).json()) == 2


def test_007_preserves_existing_inventory_on_upgrade(store):
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = store
    command.downgrade(cfg, "006")
    persist(store, "inventory", time.time(), [ITEM])
    with store.begin() as db:
        db.execute(text("UPDATE devices SET label='Living room',trust_status='approved'"))
        db.execute(text("""
            INSERT INTO device_changes(device_id,changed_at,display_name,label,trust_status,monitored)
            SELECT id,last_seen,display_name,label,trust_status,monitored FROM devices
        """))
    command.upgrade(cfg, "head")
    with store.connect() as db:
        for table in ("devices", "device_changes"):
            row = db.execute(text(f"SELECT category,label,trust_status FROM {table}")).one()
            assert row == ("", "Living room", "approved")
