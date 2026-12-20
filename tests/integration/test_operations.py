"""Disposable managed fixture rehearsal using real SQLite and an in-process API."""
import asyncio
import time
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from sqlalchemy import text

from deploy import update
from guardian.agent.worker import investigate
from guardian.api import create_app
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.smoke import check
from guardian.storage import database
from guardian.storage.retention import expire
from guardian.worker import run_once

TOKEN = "synthetic-management-credential-123456"
OLD = {"image": "fixture-1", "revision": "a"*40, "run": 1}
NEW = {"image": "fixture-2", "revision": "b"*40, "run": 2}


def client(settings, engine):
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, engine)),
                             base_url="http://localhost")


async def collect(engine, settings):
    fixture = Fixtures()
    for job in settings.intervals:
        await run_once(engine, fixture, job, settings=settings)


async def audit(settings, engine):
    headers = {"Authorization": f"Bearer {TOKEN}", "Origin": "http://localhost",
               "Idempotency-Key": str(uuid4())}
    async with client(settings, engine) as api:
        for _ in range(2):
            result = await api.patch("/api/v1/devices/1", headers=headers, json={"label": "Studio"})
            assert result.status_code == 200
            result = await api.post("/api/v1/incidents/1/investigate", headers=headers)
            assert result.status_code == 202 and result.json() == {"job_id": 1}
        assert await investigate(engine, settings)


async def verify_history(settings, engine):
    async with client(settings, engine) as api:
        detail = (await api.get("/api/v1/devices/1")).json()
        change, = detail["changes"]
        assert detail["label"] == change["label"] == "Studio"
        job, = (await api.get("/api/v1/incidents/1/investigations")).json()["jobs"]
        assert job["trigger"] == "manual" and job["status"] == "completed"
        run = (await api.get("/api/v1/agent-runs/1")).json()
        assert [tool["decision"] for tool in run["tools"]] == ["allowed"] * 3
        assert TOKEN not in str((run, detail, job))
        assert len((await api.get("/api/v1/metrics")).json()) == 10


def test_managed_fixture_recovery(tmp_path, monkeypatch, capsys, caplog):
    if not Path("frontend/dist/index.html").is_file():
        pytest.skip("build the frontend before the deployment rehearsal")
    deploy = update.Deployment(tmp_path, "owner/fixture", "fixture")
    settings = Settings(data_dir=deploy.data, agent_provider="fake")
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("GUARDIAN_NTFY_URL", "https://notify.example/private_topic")
    monkeypatch.setenv("GUARDIAN_NTFY_TOKEN", "private_token")
    connection = Mock()
    connection.getresponse.return_value.status = 200
    monkeypatch.setattr(update.http.client, "HTTPSConnection", Mock(return_value=connection))
    monkeypatch.setattr(update.os, "chown", Mock())
    monkeypatch.setattr(update, "check_first_install", Mock())
    monkeypatch.setattr(update, "command", Mock(return_value=""))
    monkeypatch.setattr(update.Deployment, "candidate", Mock(side_effect=[OLD, NEW]))
    engine = database(settings.database)
    started = []

    async def readiness(since, build):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(settings, engine)),
                                     base_url="http://localhost") as api:
            await check(api, "fixture", float(since), int(build))
            with pytest.raises(RuntimeError, match="build"):
                await check(api, "fixture", float(since), 999)

    def compose(self, release, action, *args, **kwargs):
        if action == "down":
            engine.dispose()
        elif action == "run":
            config = Config("alembic.ini")
            config.attributes["engine"] = engine
            command.upgrade(config, "head")
        elif action == "up":
            started.append(release["run"])
            monkeypatch.setenv("GUARDIAN_BUILD", str(release["run"]))
            asyncio.run(collect(engine, settings))
        elif action == "exec":
            asyncio.run(readiness(*args[-2:]))
        else:
            pytest.fail("unexpected Compose operation")

    monkeypatch.setattr(update.Deployment, "compose", compose)
    deploy.update()
    asyncio.run(audit(settings, engine))
    assert settings.database.with_suffix(".sqlite3-wal").stat().st_size > 0
    manual = deploy.backup_current()
    assert manual.stat().st_mode & 0o777 == 0o700
    assert (manual / settings.database.name).stat().st_mode & 0o777 == 0o600
    deploy.update()
    assert deploy.state["current"] == NEW
    asyncio.run(verify_history(settings, engine))
    with pytest.raises(update.DeploymentError):
        deploy.restore_current(manual.name)
    expire(engine, settings, time.time() + 200*86400)
    with engine.connect() as db:
        for table in ("tool_executions", "device_changes", "probe_results", "hourly_metrics"):
            assert db.scalar(text(f"SELECT count(*) FROM {table}")) == 0

    restarted = update.Deployment(tmp_path, deploy.repo, deploy.mode)
    restarted.rollback()
    asyncio.run(verify_history(settings, engine))
    restarted.restore_current(manual.name)
    asyncio.run(verify_history(settings, engine))
    assert started == [1, 2, 1, 1]
    state = update.Deployment(tmp_path, deploy.repo, deploy.mode).state
    assert "pending" not in state and state["current"] == OLD
    assert state["failed"] == NEW["image"] and state["highest"] == 2
    with engine.connect() as db:
        assert db.scalar(text("PRAGMA journal_mode")) == "wal"
        assert not db.execute(text("PRAGMA foreign_key_check")).fetchall()
    engine.dispose()
    messages = [call.args[2].decode() for call in connection.request.call_args_list]
    assert len(messages) == 4 and "previous version restored" in messages[2]
    assert "backup restored" in messages[3]
    output = capsys.readouterr()
    for secret in (TOKEN, "private_topic", "private_token", "Studio", "192.0.2."):
        assert secret not in str(messages) + output.out + output.err + caplog.text
