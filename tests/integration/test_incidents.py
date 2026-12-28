import json
import time

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from guardian.api import create_app
from guardian.collectors import Neighbor, Probe
from guardian.config import Settings
from guardian.engine import MIN_SAMPLES
from guardian.storage import database, persist
from guardian.storage.retention import expire


def upgrade(engine, revision="head"):
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, revision)
    return cfg


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path / "observer.sqlite3")
    upgrade(engine)
    yield engine
    engine.dispose()


def gateway(error=None, ms=10.0):
    return Probe("gateway", "192.0.2.1", "demo0", None, "error" if error else "ok",
                 None if error else ms, error)


def external(host, kind, error=None):
    status = "skipped" if error == "dns_failed" else "error" if error else "ok"
    return Probe(kind, host, "demo0", "198.51.100.1", status, None if error else 15, error)


def feed(store):
    with store.connect() as db:
        return db.execute(text("""
            SELECT i.*,e.type,e.evidence_refs AS samples FROM incidents i
            JOIN network_events e ON e.id=i.event_id ORDER BY i.id
        """)).all()


def test_restart_duplicate_and_recovery(store):
    now = time.time()
    fail = gateway("timeout")
    for i in [0, 1, 1]:
        persist(store, "gateway", now+i, [fail])
    assert not feed(store)
    store.dispose()
    for i in [2, 3, 4]:
        persist(store, "gateway", now+i, [fail])
    incident, = feed(store)
    assert incident.state == "open" and incident.opened_at == now+2
    assert len(json.loads(incident.samples)) == 3
    assert "ICMP" in incident.recommended_action
    for i, probe in enumerate([gateway(), fail, gateway()], 5):
        persist(store, "gateway", now+i, [probe])
    assert feed(store)[0].state == "open"
    store.dispose()
    persist(store, "gateway", now+8, [gateway()])
    closed, = feed(store)
    assert closed.state == "recovered" and closed.updated_at == now+8
    assert len(json.loads(closed.evidence_refs)) == 2
    for i in range(9, 12):
        persist(store, "gateway", now+i, [gateway("ping_exec_denied")])
    assert [r.state for r in feed(store)] == ["recovered", "open"]
    assert "permissions" in feed(store)[1].recommended_action


def test_external_counts_rounds_and_requires_actual_recovery(store):
    for i in range(5):
        persist(store, "external", i, [external(name, "https", "tls") for name in ("a", "b")])
        if i < 2:
            assert not feed(store)
    issue, = feed(store)
    assert issue.type == "external" and len(json.loads(issue.samples)) == 6
    for i in range(5, 8):
        persist(store, "external", i, [external(name, "https", "dns_failed") for name in ("a", "b")])
    assert feed(store)[0].state == "open"
    for i in range(8, 10):
        persist(store, "external", i, [external(name, "https") for name in ("b", "a")])
    assert feed(store)[0].state == "recovered"


@pytest.mark.parametrize("healthy", [False, True])
def test_dns_corroboration_and_uncertainty(store, healthy):
    for i in range(4):
        persist(store, "external", i, [external("a", "dns", "nxdomain"),
                                        external("a", "https", "dns_failed")])
    assert not feed(store)
    for i in range(4, 7):
        batch = [external("a", "dns", "servfail"), external("a", "https", "dns_failed")]
        if healthy:
            batch += [external("b", "dns"), external("b", "https")]
        persist(store, "external", i, batch)
    dns, = feed(store)
    assert dns.type == "dns"
    if healthy:
        assert dns.confidence == "medium"
        assert any(s["probe_type"] == "https" for s in json.loads(dns.samples))
    else:
        assert dns.confidence == "low" and "Insufficient" in dns.recommended_action


def test_latency_minimum_freeze_and_recovery(store):
    for i in range(MIN_SAMPLES - 1):
        persist(store, "gateway", i, [gateway()])
    with store.connect() as db:
        assert db.scalar(text("SELECT median FROM baselines")) is None
    persist(store, "gateway", MIN_SAMPLES, [gateway()])
    for i in range(1, 9):
        persist(store, "gateway", MIN_SAMPLES+i, [gateway(ms=90)])
        if i < 3:
            assert not feed(store)
    incident, = feed(store)
    assert incident.type == "latency"
    assert all(s["median_ms"] == s["p95_ms"] == 10 for s in json.loads(incident.samples))
    for i in [9, 10]:
        persist(store, "gateway", MIN_SAMPLES+i, [gateway()])
    assert feed(store)[0].state == "recovered"
    with store.connect() as db:
        assert db.scalar(text("SELECT p95 FROM baselines")) == 10


def test_stale_collector_deduplication_backoff_and_gap(store):
    cfg = Settings(gateway_seconds=10)
    persist(store, "gateway", 1, [gateway("timeout")], "degraded", 4, cfg)
    persist(store, "inventory", 35, [], settings=cfg)
    assert not feed(store)
    for t in [58, 59]:
        persist(store, "inventory", t, [], settings=cfg)
    incident, = feed(store)
    assert incident.type == "stale_collector" and incident.state == "open"
    for t in [60, 61]:
        persist(store, "gateway", t, [gateway("timeout")], "degraded", 2, cfg)
    incident, = feed(store)
    assert incident.state == "recovered"


def test_new_device_is_informational_and_atomic(store):
    item = Neighbor("<b>untrusted</b>", "demo", "192.0.2.4", "02:00:00:00:00:01", "fixture")
    with pytest.raises(TypeError):
        persist(store, "inventory", 1, [item, object()])
    assert not feed(store)
    persist(store, "inventory", 2, [item, item])
    persist(store, "inventory", 3, [item])
    event, = feed(store)
    assert event.type == "new_device" and event.state == "observed"
    assert json.loads(event.samples)[0]["device_id"] == 1


@pytest.mark.anyio
async def test_feed_api_and_retention(store):
    now = int(time.time() // 3600) * 3600 - 100
    cfg = Settings(raw_days=1, hourly_days=2, incident_days=3)
    for i, p in enumerate([gateway("timeout")]*3 + [gateway(ms=5), gateway(ms=15)]):
        persist(store, "gateway", now+i, [p])
    async with httpx.AsyncClient(transport=DashboardTransport(app=create_app(cfg, store)),
                                 base_url="http://localhost/api/v1/") as api:
        summary = (await api.get("overview")).json()
        assert summary["open_incidents"] == 0 and summary["incident_count"] == 1
        assert summary["probes"][0]["baseline_samples"] == 2
        assert summary["probes"][0]["median_ms"] is None
        assert (await api.get("incidents?state=open")).json() == []
        assert (await api.get("incidents?limit=1&offset=1")).json() == []
        incident, = (await api.get("incidents?state=recovered")).json()
        assert incident["updated_at"].endswith("Z")
        assert (await api.get("incidents/888")).status_code == 404
        assert (await api.get("incidents?state=invalid")).status_code == 422
        assert (await api.get("incidents?limit=500")).status_code == 422
        assert (await api.get("metrics/hourly?days=0")).status_code == 422
        rollup, = (await api.get("metrics/hourly?probe_type=gateway")).json()
        assert rollup["samples"] == 5 and rollup["errors"] == 3
        assert rollup["mean_ms"] == 10 and rollup["max_ms"] == 15
        expire(store, cfg, now+90000)
        assert (await api.get("metrics")).json() == []
        detail = (await api.get(f"incidents/{incident['id']}")).json()
        assert len(detail["evidence"]) == 3 and len(detail["recovery"]) == 2
        assert detail["evidence"][0]["error_code"] == "timeout"
        expire(store, cfg, now+270000)
        assert (await api.get("metrics/hourly")).json() == []
        assert (await api.get("incidents")).json() == []
        with store.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM network_events")) == 0


def test_open_incidents_survive_expiry(store):
    for i in range(3):
        persist(store, "gateway", i, [gateway("timeout")])
    expire(store, Settings(), 200*86400)
    assert feed(store)[0].state == "open"


def test_upgrade_existing_pi_database(tmp_path):
    engine = database(tmp_path / "existing.db")
    cfg = upgrade(engine, "001")
    with engine.begin() as db:
        db.execute(text("""
            INSERT INTO probe_results(timestamp,probe_type,target,vantage,status,latency_ms)
            VALUES (100,'gateway','192.0.2.1','demo0','ok',8)
        """))
    command.upgrade(cfg, "head")
    persist(engine, "gateway", 110, [gateway(ms=12)])
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM probe_results")) == 2
        assert db.execute(text("SELECT samples,latency_sum FROM hourly_metrics")).one() == (2, 20)
    command.downgrade(cfg, "001")
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM probe_results")) == 2
    engine.dispose()


def test_collector_fails_before_first_success(store):
    for t in [1, 2, 3, 4]:
        persist(store, "gateway", t, [], "error")
    issue, = feed(store)
    assert issue.type == "stale_collector" and issue.state == "open"
    persist(store, "gateway", 5, [gateway()])
    persist(store, "gateway", 6, [], "error")
    persist(store, "gateway", 7, [gateway()])
    assert feed(store)[0].state == "open"
    persist(store, "gateway", 8, [gateway()])
    assert feed(store)[0].state == "recovered"


def test_expiry_preserves_latest_observation_and_open_baseline(store):
    for i in range(MIN_SAMPLES):
        persist(store, "gateway", i, [gateway()])
    for i in range(3):
        persist(store, "gateway", MIN_SAMPLES+i, [gateway(ms=80)])
    for i in range(2):
        item = Neighbor("Tablet", "demo", f"192.0.2.{i+1}", "02:00:00:00:00:01", "fixture")
        persist(store, "inventory", MIN_SAMPLES+3+i, [item])
    expire(store, Settings(), 200*86400)
    with store.connect() as db:
        assert db.scalars(text("SELECT ip FROM device_observations")).all() == ["192.0.2.2"]
        assert db.scalar(text("SELECT median FROM baselines")) == 10
    issue, = feed(store)
    assert issue.type == "latency" and issue.state == "open"


@pytest.mark.anyio
async def test_scheduled_outage_demo(store):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from guardian.collectors.fixture import Fixtures
    from guardian.worker import schedule

    cfg = Settings(gateway_seconds=5, fixture_outage=True)
    elapsed = 0.0
    start = time.time()
    transitions = []
    async with httpx.AsyncClient(transport=DashboardTransport(app=create_app(cfg, store)),
                                 base_url="http://localhost/api/v1/") as api:
        async def advance(delay):
            nonlocal elapsed
            issues = (await api.get("incidents?limit=1")).json()
            if issues and issues[0]["type"] == "gateway":
                state = issues[0]["state"]
                if not transitions or transitions[-1][1] != state:
                    transitions.append((elapsed, state))
            elapsed += delay
            if elapsed > 130:
                raise asyncio.CancelledError

        with patch("guardian.worker.time") as clock, \
                patch("guardian.worker.random.uniform", return_value=1), \
                patch("guardian.worker.asyncio", SimpleNamespace(sleep=advance)):
            clock.monotonic.side_effect = lambda: elapsed
            clock.time.side_effect = lambda: start + elapsed
            with pytest.raises(asyncio.CancelledError):
                await schedule(cfg, store, Fixtures(outage=cfg.fixture_outage))
        assert transitions == [(30, "open"), (115, "recovered")]
        assert (await api.get("overview")).json()["open_incidents"] == 0
        assert len((await api.get("incidents?state=recovered")).json()) == 1
    with store.connect() as db:
        assert db.scalar(text("PRAGMA integrity_check")) == "ok"
        assert db.execute(text("PRAGMA foreign_key_check")).all() == []


@pytest.mark.anyio
async def test_health_history_weighted_and_missing(store):
    now = int(time.time()//3600)*3600
    persist(store, "external", now-3600, [external("a.example", "dns", "timeout"),
                                        external("a.example", "https", "dns_failed")])
    persist(store, "external", now, [external("a.example", "dns"), external("b.example", "dns")])
    for i in range(3):
        persist(store, "gateway", now-7200+i, [gateway("timeout")])
    persist(store, "gateway", now-3600, [gateway(ms=60)])
    persist(store, "gateway", now, [gateway(ms=15), gateway(ms=15)])
    store.dispose()
    async with httpx.AsyncClient(transport=DashboardTransport(app=create_app(Settings(), store)),
                                 base_url="http://localhost") as api:
        path = "/api/v1/health-history?days="
        assert (await api.get(path+"365")).status_code == 422
        for days, count in [(1, 24), (7, 7), (30, 30)]:
            data = (await api.get(path+str(days))).json()
            assert len(data["buckets"]) == count
            assert data["buckets"][0]["checks"]["gateway"]["attempts"] == 0
            total = data["total"]
            assert total["incidents"] == {"gateway": 1, "stale_collector": 2}
            assert total["checks"]["gateway"] == {
                "attempts": 6, "errors": 3, "skipped": 0, "mean_ms": 30, "max_ms": 60, "hours": 3}
            assert total["checks"]["dns"]["errors"] == 1
            assert total["checks"]["https"]["attempts"] == 0
            assert total["checks"]["https"]["mean_ms"] is None
            assert total["checks"]["https"]["skipped"] == 1
