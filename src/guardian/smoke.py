"""Offline release test and post-deployment checks inside the running API."""
import asyncio
import sys
from datetime import datetime
from pathlib import Path

import httpx
from alembic import command
from alembic.config import Config

from guardian.api import create_app
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.storage import database
from guardian.worker import run_once


async def check(api: httpx.AsyncClient, mode: str, since: float) -> None:
    for path in ("/", "/healthz", "/readyz", "/api/v1/overview"):
        response = await api.get(path)
        response.raise_for_status()
    info = response.json()
    if info["mode"] != mode or not info["probes"] or not info["collectors"]:
        raise RuntimeError("missing probe batch or unexpected mode")
    for job in info["collectors"]:
        completed = job["completed_at"]
        if not completed or job["stale"] or datetime.fromisoformat(completed).timestamp() < since:
            raise RuntimeError("waiting for new collector samples")


async def offline(directory: Path) -> None:
    settings = Settings(data_dir=directory)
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
        if len((await api.get("/api/v1/devices")).json()) != 4:
            raise RuntimeError("fixture inventory failed")
    engine.dispose()


async def running(mode: str, since: float) -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False) as api:
        await check(api, mode, since)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        asyncio.run(offline(Path("/app/data")))
    else:
        asyncio.run(running(sys.argv[1], float(sys.argv[2])))
