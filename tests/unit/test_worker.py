import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.worker import run_once, schedule


@pytest.mark.anyio
async def test_scheduler_backoff_and_recovery():
    now = 0.0
    starts = []

    async def sleep(delay):
        nonlocal now
        now += delay

    async def run(engine, collector, job, failures, settings):
        starts.append((job, now))
        if len(starts) == 6:
            raise asyncio.CancelledError
        return len(starts) > 1

    settings = Settings(gateway_seconds=5, external_seconds=60, inventory_seconds=300)
    with patch("guardian.worker.expire") as expire, patch("guardian.worker.time") as clock, \
            patch("guardian.worker.random.uniform", return_value=1), \
            patch("guardian.worker.asyncio.sleep", side_effect=sleep), \
            patch("guardian.worker.run_once", side_effect=run):
        clock.monotonic.side_effect = lambda: now
        with pytest.raises(asyncio.CancelledError):
            await schedule(settings, AsyncMock(), Fixtures())
    expire.assert_called_once()
    assert starts == [("gateway", 0), ("external", 0), ("inventory", 0),
                      ("gateway", 10), ("gateway", 15), ("gateway", 20)]


@pytest.mark.anyio
async def test_failed_collector_records_backoff_without_logging_details(caplog):
    collector = AsyncMock()
    collector.collect.side_effect = OSError("private device detail")
    with patch("guardian.worker.persist") as persist:
        assert not await run_once(AsyncMock(), collector, "inventory", failures=1)
    assert persist.call_args.args[3:6] == ([], "error", 4)
    assert "Collector inventory failed (OSError)" in caplog.text
    assert "private device detail" not in caplog.text
