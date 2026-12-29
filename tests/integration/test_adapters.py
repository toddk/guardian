import asyncio
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from guardian.adapters import INTERFACE, REGISTRY, Adapter, read_interface
from guardian.adapters.runtime import collect, statuses
from guardian.api import create_app
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.enroll import issue
from guardian.preferences import effective
from guardian.storage import database
from guardian.worker import schedule, scheduled_intervals

PANEL = "/api/v1/admin/settings"
PASSWORD = "synthetic local owner"
OVERVIEW = "/api/v1/overview"
HEADERS = {"Origin": "https://localhost", "X-Guardian-Action": "dashboard"}


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path / "integration.sqlite3")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "007")
    yield engine
    engine.dispose()


def values(value):
    return {c.key: value for c in INTERFACE.counters}


def test_linux_reader_uses_only_declared_statistics(tmp_path):
    directory = tmp_path / "demo0" / "statistics"
    directory.mkdir(parents=True)
    for field in INTERFACE.counters:
        (directory / field.key).write_text("500\n")
    (directory / "unrelated").write_text("private")
    assert read_interface("demo0", tmp_path) == values(500)
    for name in ["..", "/tmp", "demo0/other"]:
        with pytest.raises(ValueError):
            read_interface(name, tmp_path)
    (directory / "rx_packets").write_text("invalid")
    with pytest.raises(ValueError):
        read_interface("demo0", tmp_path)


@pytest.mark.anyio
async def test_authorization_retirement_and_restart(store, scope):
    base = Settings(mode="live", live=scope)
    live, synthetic = AsyncMock(return_value=values(10)), AsyncMock()
    adapter = Adapter(INTERFACE, live, synthetic)
    assert not await collect(store, base, adapter)
    live.assert_not_called()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(base, store)),
                                 base_url="https://localhost", headers=HEADERS) as api:
        assert (await api.get(PANEL)).status_code == 401
        assert (await api.post("/api/v1/admin/enroll", json={
            "password": PASSWORD, "code": issue(store)})).status_code == 204
        panel = (await api.get(PANEL)).json()
        assert panel["integrations"][0]["key"] == "interface"
        assert panel["values"]["integrations"] == []
        for invalid in [["unknown"], ["interface", "interface"], ["https://private.example"]]:
            assert (await api.post(PANEL, json={"revision": 0, "changes": {
                "integrations": invalid}})).status_code == 422
        edit = {"revision": 0, "changes": {"integrations": ["interface"]}}
        assert (await api.post(PANEL, json=edit)).status_code == 401
        edit["password"] = PASSWORD
        assert (await api.post(PANEL, json=edit)).status_code == 403
        edit["authorize_integrations"] = True
        assert (await api.post(PANEL, json=edit)).status_code == 204
        assert (await api.get(OVERVIEW)).json()["integrations"][0]["state"] == "waiting"
        store.dispose()
        enabled = effective(store, base)
        assert scheduled_intervals(enabled)["adapter:interface"] == 60
        assert await collect(store, base, adapter)
        live.assert_awaited_once_with(scope.interface)
        synthetic.assert_not_called()
        store.dispose()
        overview = (await api.get(OVERVIEW)).json()
        assert overview["integrations"][0]["values"] == values(10)
        assert overview["incident_count"] == 0
        assert "adapter:interface" not in {c["job"] for c in overview["collectors"]}
        moved = Settings(mode="live", live=scope.model_copy(update={"interface": "eth1"}))
        assert not await collect(store, moved, adapter)
        assert not effective(store, moved).integrations

        async def revoke(interface):
            off = {"revision": 1, "password": PASSWORD, "changes": {"integrations": []}}
            assert (await api.post(PANEL, json=off)).status_code == 204
            return values(20)

        live.side_effect = revoke
        assert not await collect(store, base, adapter)
        assert (await api.get(OVERVIEW)).json()["integrations"] == []
        with store.connect() as db:
            assert not db.scalar(text("SELECT count(*) FROM network_events"))
            assert db.scalar(text("SELECT count(*) FROM jobs")) == 0


@pytest.mark.anyio
async def test_isolated_failures_resets_and_redaction(store, caplog):
    config = Settings(integrations=("interface",))
    live = AsyncMock()
    fixture = AsyncMock(side_effect=[
        values(100), values(125), values(2), values(10), TimeoutError("private"),
        ValueError("private"), {"private": 23}, values(-1), RuntimeError("private"),
    ])
    adapter = Adapter(INTERFACE, live, fixture)
    with patch("guardian.adapters.runtime.time") as clock:
        for i, expected in enumerate(["ready"]*4+["timeout", "invalid_data", "invalid_data",
                                                   "invalid_data", "unavailable"]):
            now = time.time()+60*i+(600 if i >= 3 else 0)
            clock.time.return_value = now
            assert await collect(store, config, adapter) == (expected == "ready")
            with store.connect() as db:
                status, = statuses(db, config, now)
                assert status.state == expected
                if i == 1:
                    assert status.changes == values(25) and status.interval == 60
                    assert statuses(db, config, now+180)[0].state == "stale"
                else:
                    assert status.changes == {}
                if i >= 4:
                    assert status.values == values(10)
                raw, = db.scalars(text("SELECT evidence_refs FROM network_events"))
                assert "private" not in raw and "private" not in status.model_dump_json()
    assert "private" not in caplog.text
    live.assert_not_called()


@pytest.mark.anyio
async def test_adapter_independent_backoff(store, monkeypatch):
    now = 0.0
    starts = []
    gateway = []

    async def sleep(delay):
        nonlocal now
        now += delay

    async def read(source):
        starts.append(now)
        if len(starts) == 3:
            raise asyncio.CancelledError
        if len(starts) == 1:
            raise OSError()
        return values(1)

    async def regular(engine, collector, job, failures, settings):
        if job == "gateway":
            gateway.append(now)
        return True

    monkeypatch.setitem(REGISTRY, "interface", Adapter(INTERFACE, AsyncMock(), read))
    with patch("guardian.worker.time") as clock, patch("guardian.worker.expire"), \
            patch("guardian.worker.random.uniform", return_value=1), \
            patch("guardian.worker.asyncio.sleep", side_effect=sleep), \
            patch("guardian.worker.run_once", side_effect=regular):
        clock.monotonic.side_effect = lambda: now
        with pytest.raises(asyncio.CancelledError):
            await schedule(Settings(integrations=("interface",)), store, Fixtures())
    assert starts == [0, 120, 180]
    assert gateway[:6] == [0, 30, 60, 90, 120, 150]
