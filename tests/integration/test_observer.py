import time
import tomllib
import traceback
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from guardian.api import create_app
from guardian.collectors import Neighbor, Probe
from guardian.collectors.fixture import Fixtures
from guardian.collectors.live import LiveCollector
from guardian.config import Settings, load
from guardian.storage import database, persist
from guardian.worker import run_once


def migrate(engine):
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")
    return cfg


def client(settings, engine):
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, engine)),
                             base_url="http://localhost")


@pytest.mark.parametrize("content", ["token: private", "mode: live\ntoken: private", "token: [private"])
def test_invalid_config_traceback_hides_values(tmp_path, monkeypatch, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    monkeypatch.setenv("GUARDIAN_CONFIG", str(path))
    with pytest.raises(ValueError, match="Invalid Guardian configuration") as info:
        load()
    assert "private" not in "".join(traceback.format_exception(info.value))


@pytest.mark.anyio
@pytest.mark.parametrize("build", [None, "", "68"])
async def test_overview_reports_running_build(tmp_path, monkeypatch, build):
    if build is None:
        monkeypatch.delenv("GUARDIAN_BUILD", raising=False)
    else:
        monkeypatch.setenv("GUARDIAN_BUILD", build)
    settings = Settings(data_dir=tmp_path)
    engine = database(settings.database)
    migrate(engine)
    async with client(settings, engine) as api:
        overview = (await api.get("/api/v1/overview")).json()
        project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
        assert overview["version"] == project["version"]
        assert overview["build"] == (68 if build else None)
    engine.dispose()


@pytest.mark.anyio
async def test_fixture_restart(tmp_path: Path):
    settings = Settings(data_dir=tmp_path)
    engine = database(settings.database)
    async with client(settings, engine) as api:
        assert (await api.get("/healthz")).status_code == 200
        assert (await api.get("/readyz")).status_code == 503
        migrate(engine)
        assert (await api.get("/readyz")).status_code == 503
        collector = Fixtures()
        for job in settings.intervals:
            assert await run_once(engine, collector, job)
        assert (await api.get("/readyz")).status_code == 200
        overview = (await api.get("/api/v1/overview")).json()
        assert overview["mode"] == "fixture" and overview["device_count"] == 4
        assert len(overview["probes"]) == 5
        assert all(c["completed_at"].endswith("Z") for c in overview["collectors"])
        await run_once(engine, collector, "inventory")
    engine.dispose()

    reopened = database(settings.database)
    cfg = migrate(reopened)
    with reopened.connect() as db:
        assert db.scalar(text("PRAGMA journal_mode")) == "wal"
        assert db.scalar(text("PRAGMA foreign_keys")) == 1
    async with client(settings, reopened) as api:
        assert len((await api.get("/api/v1/devices")).json()) == 5
        assert len((await api.get("/api/v1/devices/1")).json()["observations"]) == 2
        assert len((await api.get("/api/v1/metrics")).json()) == 5
        await run_once(reopened, Fixtures(), "external")
        url = "/api/v1/metrics?probe_type=dns&target=north.example"
        assert len((await api.get(url)).json()) == 2
        assert len((await api.get(url+"&limit=1&offset=1")).json()) == 1
        for path in ("metrics?minutes=99999", "devices?limit=0", "metrics?probe_type=bad"):
            assert (await api.get("/api/v1/"+path)).json() == {"error": "invalid_parameters"}
        assert (await api.get("/api/v1/devices/999")).status_code == 404
        assert (await api.patch("/api/v1/devices/1")).status_code == 422
        assert (await api.get("/", headers={"Host":"untrusted.example"})).status_code == 400
        persist(reopened, "gateway", time.time()-200, [])
        assert (await api.get("/readyz")).status_code == 503
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    reopened.dispose()


def test_identity_and_atomic_batch(tmp_path):
    engine = database(tmp_path / "test.db")
    migrate(engine)
    name = "<script>alert(1)</script>"
    a = Neighbor(name, "demo", "192.0.2.1", "02:00:00:00:00:01", "fixture")
    b = Neighbor(name, "demo", a.ip, "02:00:00:00:00:02", "fixture")
    persist(engine, "inventory", time.time(), [a,b])
    with pytest.raises(TypeError):
        persist(engine, "inventory", time.time(), [a,object()])
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM devices")) == 2
        assert db.scalar(text("SELECT count(*) FROM device_observations")) == 2
        assert db.scalar(text("SELECT display_name FROM devices LIMIT 1")) == name
    engine.dispose()


@pytest.mark.anyio
async def test_backoff_and_reconfigured_targets(tmp_path, scope):
    from guardian.collectors import Probe

    settings = Settings(data_dir=tmp_path, mode="live", live=scope)
    engine = database(settings.database)
    migrate(engine)
    sample = Probe("https", "one.example", "eth0", "9.9.9.9", "error", None, "timeout")
    persist(engine, "external", time.time()-180, [sample], "degraded", retry_factor=4)
    async with client(settings, engine) as api:
        info = (await api.get("/api/v1/overview")).json()
        assert len(info["probes"]) == 1
        assert not next(c for c in info["collectors"] if c["job"] == "external")["stale"]
    changed = scope.model_copy(update={"allowed_hosts": ("three.example", "four.example")})
    async with client(Settings(data_dir=tmp_path, mode="live", live=changed), engine) as api:
        assert not (await api.get("/api/v1/overview")).json()["probes"]
    engine.dispose()


@pytest.mark.anyio
async def test_optional_comparison_backoff_and_release_readiness(tmp_path, scope):
    base = Settings(mode="live", live=scope, data_dir=tmp_path, external_seconds=10)
    enabled = base.model_copy(update={"live": scope.model_copy(update={"restriction_control": "8.8.8.8"})})
    assert enabled.intervals["restriction"] == 60 and "restriction" not in base.intervals
    engine = database(base.database)
    migrate(engine)
    now = time.time()
    persist(engine, "gateway", now-2, [Probe("gateway", "192.168.1.1", "eth0", None, "ok", 1)],
            settings=enabled)
    normal = [Probe(kind, "one.example", "eth0", "9.9.9.9", "ok", 3) for kind in ("dns", "https")]
    persist(engine, "external", now-1, normal, settings=enabled)
    async with client(enabled, engine) as api:
        assert (await api.get("/releasez")).json()["complete"]
        assert (await api.get("/readyz")).status_code == 200
        with patch("guardian.collectors.linux.source_address", return_value="192.168.1.73"), \
                patch("dns.asyncquery.udp", side_effect=TimeoutError), \
                patch("dns.asyncquery.tcp", side_effect=ConnectionRefusedError), \
                patch("guardian.collectors.live.https") as direct:
            for attempt in range(3):
                assert not await run_once(engine, LiveCollector(enabled.live, 1), "restriction",
                                          attempt, enabled)
            assert direct.await_count == 3
        overview = (await api.get("/api/v1/overview")).json()
        assert overview["restriction"]["signal"]
        assert (await api.get("/releasez")).json()["complete"]
        incident = (await api.get("/api/v1/incidents/1")).json()
        assert {s["probe_type"] for s in incident["evidence"]} >= {"gateway", "https", "direct_https"}
        with engine.connect() as db:
            assert dict(db.execute(text("SELECT job,retry_factor FROM collectors")).all()) == {
                "restriction": 8, "external": 1, "gateway": 1}
    persist(engine, "external", time.time(), normal, settings=base)
    async with client(base, engine) as api:
        assert (await api.get("/api/v1/overview")).json()["restriction"] is None
        retired = (await api.get("/api/v1/incidents/1")).json()
        assert retired["state"] == "observed" and not retired["recovery"]
    engine.dispose()
