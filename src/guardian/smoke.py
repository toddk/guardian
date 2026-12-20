"""Offline release test and post-deployment checks inside the running API."""
import asyncio
import secrets
import sys
from datetime import datetime
from pathlib import Path

import httpx
from alembic import command
from alembic.config import Config

from guardian.agent.worker import investigate
from guardian.api import create_app
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.enroll import issue as issue_code
from guardian.storage import database
from guardian.worker import run_once


async def check(api: httpx.AsyncClient, mode: str, since: float, build: int | None = None) -> None:
    for path in ("/", "/healthz", "/readyz", "/releasez"):
        response = await api.get(path)
        response.raise_for_status()
    info = response.json()
    if build is not None and info["build"] != build:
        raise RuntimeError("unexpected API build")
    if info["mode"] != mode or not info["complete"]:
        raise RuntimeError("missing probe batch or unexpected mode")
    if not info["oldest"] or datetime.fromisoformat(info["oldest"]).timestamp() < since:
        raise RuntimeError("waiting for new collector samples")
    if (await api.get("/api/v1/overview")).status_code != 401:
        raise RuntimeError("dashboard authentication required")


async def offline(directory: Path) -> None:
    settings = Settings(data_dir=directory, agent_provider="fake")
    if settings.database.exists():
        raise RuntimeError("smoke test requires an empty database directory")
    engine = database(settings.database)
    config = Config("alembic.ini")
    config.attributes["engine"] = engine
    command.upgrade(config, "head")
    fixtures = Fixtures()
    for job in settings.intervals:
        await run_once(engine, fixtures, job)
    transport = httpx.ASGITransport(app=create_app(settings, engine))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as api:
        await check(api, "fixture", 0)
        result = await api.post("/api/v1/admin/enroll",
                                headers={"Origin": "http://localhost", "X-Guardian-Action": "dashboard"},
                                json={"code": issue_code(engine), "password": secrets.token_urlsafe(32)})
        result.raise_for_status()
        services = await api.get("/api/v1/services")
        if services.status_code != 200 or services.json() != []:
            raise RuntimeError("unexpected default service monitors")
        if len((await api.get("/api/v1/devices")).json()) != 4:
            raise RuntimeError("fixture inventory failed")
        detail = (await api.get("/api/v1/devices/1")).json()
        if detail["monitored"] or detail["observations"][0]["hostname"] != "studio-laptop.local":
            raise RuntimeError("fixture device history failed")
        report = (await api.get("/api/v1/devices/1/diagnostics")).json()
        if report.get("check_id") is not None or not report["evidence"]:
            raise RuntimeError("fixture diagnostics failed")
        # Exercise the threshold, deduplication and recovery without network access.
        outage = Fixtures(outage=True)
        for expected in [0, 0, 1, 1, 1, 0]:
            await run_once(engine, outage, "gateway", settings=settings)
            info = (await api.get("/api/v1/overview")).json()
            if info["open_incidents"] != expected:
                raise RuntimeError("unexpected active incident count")
        recovered = (await api.get("/api/v1/incidents?state=recovered")).json()
        if len(recovered) != 1:
            raise RuntimeError("incident recovery failed")
        issue = (await api.get(f"/api/v1/incidents/{recovered[0]['id']}")).json()
        if len(issue["evidence"]) != 3 or len(issue["recovery"]) != 2:
            raise RuntimeError("missing incident evidence")
        if not await investigate(engine, settings):
            raise RuntimeError("automatic investigation was not queued")
        history = (await api.get(f"/api/v1/incidents/{issue['id']}/investigations")).json()
        attempt = history["jobs"][0]["attempts"][0]
        audit = (await api.get(f"/api/v1/agent-runs/{attempt['id']}")).json()
        if audit["status"] != "completed" or audit["outcome"]["status"] != "resolved":
            raise RuntimeError("offline investigation failed")
    engine.dispose()


async def running(mode: str, since: float, build: int | None = None) -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False) as api:
        await check(api, mode, since, build)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        asyncio.run(offline(Path("/app/data")))
    else:
        expected_build = int(sys.argv[3]) if len(sys.argv) > 3 else None
        asyncio.run(running(sys.argv[1], float(sys.argv[2]), expected_build))
