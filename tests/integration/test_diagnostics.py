import json
import time
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from guardian.agent.queue import claim
from guardian.agent.schema import Decision, Denied
from guardian.agent.tools import Dispatcher
from guardian.agent.worker import investigate
from guardian.api import create_app
from guardian.collectors import Check, Neighbor, Probe
from guardian.config import Settings
from guardian.diagnostics import diagnose
from guardian.storage import database, persist
from guardian.storage.devices import watches

BASE = "/api/v1/devices/1"
TOKEN = "test" * 10
AUTH = {"Origin": "http://localhost", "Authorization": f"Bearer {TOKEN}"}
IP = "192.0.2.40"
ITEM = Neighbor("private bike", "demo0", IP, "02:12:00:00:00:01", "fixture", "secret.local")
PEER = replace(ITEM, name="private peer", ip="192.0.2.41", mac="02:12:00:00:00:02")
CFG = Settings(agent_provider="fake", agent_auto=False, agent_active_probes=True)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    db = database(tmp_path / "diagnostics.db")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = db
    command.upgrade(cfg, "head")
    persist(db, "inventory", time.time()-900, [ITEM, PEER])
    with db.begin() as conn:
        conn.execute(text("UPDATE devices SET monitored=1,monitor_since=:t"), {"t": time.time()-800})
    yield db
    db.dispose()


def api(store, settings=CFG):
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, store)),
                             base_url="http://localhost")


def network(store, now, gateway=None, dns=None, https=None):
    persist(store, "gateway", now, [Probe(
        "gateway", "192.0.2.1", "demo0", None, "error" if gateway else "ok", None, gateway
    )])
    samples = []
    for name in ("north.example", "south.example"):
        for kind, error in (("dns", dns), ("https", https)):
            if kind == "https" and dns:
                error = "dns_failed"
            status = "skipped" if error == "dns_failed" else "error" if error else "ok"
            samples.append(Probe(kind, name, "demo0", "198.51.100.1", status, None, error))
        dns, https = None, None
    persist(store, "external", now, samples)


def readings(store, now, status="timeout", other="ok", settings=CFG):
    first, second = watches(store)
    persist(store, "inventory", now, [Check(first, IP, status), Check(second, PEER.ip, other)],
            settings=settings)


def report(store, now, check_id=None):
    with store.connect() as db:
        return diagnose(db, CFG, 1, now, check_id)


def isolated(store, at):
    network(store, at-10)
    for i, status in enumerate(["ok", "timeout", "timeout", "timeout"]):
        readings(store, at-90+30*i, status)


@pytest.mark.anyio
async def test_local_report_with_ai_disabled_is_read_only_and_time_aligned(store):
    at = time.time()-20
    isolated(store, at)
    network(store, at+1, dns="timeout")
    async with api(store, Settings()) as client:
        with patch("guardian.collectors.live.ping") as ping:
            data = (await client.get(BASE + "/diagnostics")).json()
            ping.assert_not_awaited()
        assert data["confidence"] == "medium" and "isolated" in data["summary"]
        samples = data["evidence"]
        probes = [s for s in samples if s["source"] == "probe"]
        assert len(probes) == 5 and all(s["status"] == "ok" for s in probes)
        assert [s["status"] for s in samples if s["source"] == "peer"] == ["ok"]
        assert PEER.ip not in json.dumps(data)
        assert any(s.get("related_type") == "device_reachability" for s in samples)
        checks = (await client.get(BASE)).json()["checks"]
        assert checks[0]["id"] == data["check_id"]
        key = {**AUTH, "Idempotency-Key": str(uuid4())}
        assert (await client.post(BASE + "/investigate?check_id=1", headers=key)).status_code == 403
    with store.connect() as db:
        assert not db.scalar(text("SELECT count(*) FROM jobs"))
        assert not db.scalar(text("SELECT count(*) FROM network_events WHERE type='device_review'"))


@pytest.mark.parametrize("kwargs,phrase", [
    ({"gateway": "timeout"}, "gateway"),
    ({"gateway": "ping_exec_denied"}, "running ping"),
    ({"dns": "servfail"}, "DNS failed"),
    ({"dns": "nxdomain"}, "hostname"),
    ({"https": "tls"}, "HTTPS checks failed"),
])
def test_network_failures_cannot_be_called_isolated(store, kwargs, phrase):
    at = time.time()-10
    isolated(store, at)
    network(store, at-1, **kwargs)
    result = report(store, at)
    assert result.confidence == "low" and phrase in result.summary
    if "dns" in kwargs:
        assert any(r.status == "skipped" for r in result.evidence)


def test_stale_missing_unknown_shared_and_unmonitored(store):
    at = time.time()-10
    assert "No recent" in report(store, at).summary
    readings(store, at-3, "unknown")
    assert "could not confirm" in report(store, at-3).summary
    readings(store, at-2)
    assert "incomplete" in report(store, at-2).summary
    network(store, at-1)
    readings(store, at, other="timeout")
    assert "Multiple" in report(store, at).summary
    delayed = report(store, at+700)
    assert delayed.check_id is None and "delayed" in delayed.summary
    with store.begin() as db:
        db.execute(text("UPDATE devices SET monitored=0,monitor_since=NULL"))
    assert "off" in report(store, at).summary


@pytest.mark.anyio
async def test_prior_check_uses_original_time_and_excludes_foreign_evidence(store):
    at = time.time()-700
    persist(store, "inventory", at-15, [replace(ITEM, ip="192.0.2.55")])
    persist(store, "inventory", at-10, [ITEM])
    for t in (at-3, at-2, at-1):
        network(store, t, gateway="timeout")
    readings(store, at)
    for t in (at+1, at+2):
        network(store, t)
    readings(store, at+4, "ok")
    async with api(store) as client:
        data = (await client.get(BASE + "/diagnostics?check_id=1")).json()
        assert "gateway" in data["summary"]
        assert any(s.get("previous_ip") == "192.0.2.55" for s in data["evidence"])
        assert any(s.get("related_type") == "gateway" and s["status"] == "open"
                   for s in data["evidence"])
        assert all(s["timestamp"] <= data["compared_at"] for s in data["evidence"])
        for key, code in (("2", 404), ("9999", 404), ("0", 422), ("abc", 422), ("9"*30, 422)):
            assert (await client.get(BASE + "/diagnostics?check_id="+key)).status_code == code
        assert (await client.get("/api/v1/devices/999/diagnostics")).status_code == 404


def test_excludes_wrong_resolver_old_target_and_stale_probes(store):
    at = time.time()-1
    isolated(store, at)
    with store.begin() as db:
        db.execute(text("UPDATE probe_results SET resolver='secret' WHERE probe_type='dns'"))
        db.execute(text("UPDATE probe_results SET timestamp=:t WHERE probe_type='gateway'"),
                   {"t": at-600})
        db.execute(text("UPDATE probe_results SET target='other' WHERE probe_type='https'"))
    data = report(store, at)
    assert data.confidence == "low" and "incomplete" in data.summary
    assert all(s.status == "missing" for s in data.evidence if s.source == "probe")


@pytest.mark.anyio
async def test_device_review_policy_idempotency_snapshot_and_privacy(store):
    at = time.time()-5
    isolated(store, at)
    async with api(store) as client:
        path = BASE + "/investigate?check_id=7"
        headers = {**AUTH, "Idempotency-Key": str(uuid4())}
        again = {**AUTH, "Idempotency-Key": str(uuid4())}
        assert (await client.post(path, headers=AUTH)).status_code == 422
        assert (await client.post(path, headers={"Idempotency-Key": str(uuid4())})).status_code == 401
        bad = {**headers, "Origin": "https://other.example"}
        assert (await client.post(path, headers=bad)).status_code == 403
        assert (await client.post(BASE+"/investigate?check_id=2", headers=headers)).status_code == 404
        first = await client.post(path, headers=headers)
        assert first.status_code == 202
        assert (await client.post(path, headers=headers)).json() == first.json()
        assert (await client.post(path, headers=again)).status_code == 409
        assert (await client.post(BASE+"/investigate?check_id=1", headers=headers)).status_code == 409
        with store.begin() as db:
            db.execute(text("DELETE FROM device_checks"))
            db.execute(text("DELETE FROM probe_results"))
            assert db.scalar(text("SELECT count(*) FROM network_events WHERE type='device_review'")) == 1
        assert await investigate(store, CFG)
        assert (await client.post(path, headers=headers)).json() == first.json()
        assert (await client.post(path, headers=again)).status_code == 429
        history = (await client.get(BASE+"/investigations")).json()
        job, = history["jobs"]
        assert job["compared_at"] and job["status"] == "completed"
        assert (await client.get("/api/v1/devices/2/investigations")).json()["jobs"] == []
        incident = f"/api/v1/incidents/{job['incident_id']}"
        assert (await client.get(incident)).json()["state"] == "observed"
        assert (await client.post(incident+"/investigate", headers=again)).status_code == 409
        run = (await client.get("/api/v1/agent-runs/1")).json()
        assert [item["seconds_before"] for item in run["context"][:4]] == [0, 30, 60, 90]
        assert run["outcome"]["status"] == "inconclusive"
        assert [t["tool"] for t in run["tools"]] == ["record_findings"]
        assert {"peer", "dns", "https", "gateway", "device_reachability"} <= {
            s["kind"] for s in run["context"]
        }
        for secret in ("private", "secret.local", ITEM.mac, "192.0.2.", "example", TOKEN, "demo0"):
            assert secret not in json.dumps(run)


@pytest.mark.anyio
async def test_review_cannot_initiate_probes_even_when_agent_active(store):
    readings(store, time.time()-1)
    async with api(store) as client:
        headers = {**AUTH, "Idempotency-Key": str(uuid4())}
        await client.post(BASE + "/investigate?check_id=1", headers=headers)
    task = claim(store, CFG, "fake", time.time())
    dispatcher = Dispatcher(store, CFG, task)
    assert dispatcher.context()["active_targets"] == []
    with pytest.raises(Denied, match="snapshot_only"):
        await dispatcher.dispatch(Decision(tool="test_connectivity", target="gateway",
                                           device_id=None, findings=None))


@pytest.mark.anyio
async def test_automatic_alert_gets_correlated_evidence(store):
    at = time.time()-5
    config = Settings(agent_provider="fake")
    network(store, at-4)
    for i, status in enumerate(("ok", "timeout", "timeout", "timeout")):
        readings(store, at-3+i, status, settings=config)
    assert await investigate(store, config)
    async with api(store, config) as client:
        run = (await client.get("/api/v1/agent-runs/1")).json()
        assert any(item["kind"] == "peer" for item in run["context"])
        assert any(item["kind"] == "gateway" for item in run["context"])


def test_restart_does_not_reuse_previous_reply_for_review(store):
    at = time.time()-5
    isolated(store, at)
    with store.begin() as db:
        db.execute(text("UPDATE devices SET monitor_since=:start WHERE id=1"), {"start": at-70})
    latest = report(store, at)
    assert latest.confidence == "low"
    assert len([s for s in latest.evidence if s.source == "device_check"]) == 3
    assert latest == report(store, at, latest.check_id)


def test_unresolved_wider_incident_prevents_isolated_diagnosis(store):
    at = time.time()-5
    for offset in (30, 25, 20):
        network(store, at-offset, gateway="timeout")
    isolated(store, at)
    result = report(store, at)
    assert result.confidence == "low" and "still open" in result.summary
    assert any("incident #" in step for step in result.next_steps)


def test_address_change_compares_with_last_observation_before_window(store):
    at = time.time()-5
    with store.begin() as db:
        db.execute(text("UPDATE device_observations SET observed_at=:t WHERE device_id=1"),
                   {"t": at-90000})
    persist(store, "inventory", at-1, [replace(ITEM, ip="192.0.2.82")])
    change, = [s for s in report(store, at).evidence if s.source == "address_change"]
    assert change.previous_ip == IP and change.target == "192.0.2.82"
