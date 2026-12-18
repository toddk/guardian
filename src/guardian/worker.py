import asyncio
import fcntl
import logging
import random
import time

from sqlalchemy import Engine

from guardian.collectors import Collector, Probe
from guardian.collectors.fixture import Fixtures
from guardian.collectors.live import LiveCollector
from guardian.config import Settings, load
from guardian.storage import database, persist


async def run_once(engine: Engine, collector: Collector, job: str,
                   failures: int = 0) -> bool:
    retry = 2 ** min(3, failures + 1)
    try:
        batch = await collector.collect(job)
    except Exception as error:
        logging.error("Collector %s failed (%s)", job, type(error).__name__)
        persist(engine, job, time.time(), [], "error", retry)
        return False
    failed = any(isinstance(item, Probe) and item.status == "error" for item in batch)
    persist(engine, job, time.time(), batch, "degraded" if failed else "ok", retry if failed else 1)
    return not failed


async def schedule(settings: Settings, engine: Engine, collector: Collector) -> None:
    intervals = settings.intervals
    if settings.live and not settings.live.discovery:
        del intervals["inventory"]
    due = dict.fromkeys(intervals, 0.0)
    failures = dict.fromkeys(intervals, 0)
    while True:
        job = min(due, key=due.__getitem__)
        await asyncio.sleep(max(0.0, due[job] - time.monotonic()))
        success = await run_once(engine, collector, job, failures[job])
        failures[job] = 0 if success else min(3, failures[job] + 1)
        delay = intervals[job] * 2 ** failures[job]
        due[job] = time.monotonic() + delay * random.uniform(0.95, 1.05)


def main() -> None:
    settings = load()
    engine = database(settings.database)
    with settings.database.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Guardian worker already running") from None
        collector: Collector = (
            LiveCollector(settings.live, settings.timeout_seconds) if settings.live else Fixtures()
        )
        asyncio.run(schedule(settings, engine, collector))


if __name__ == "__main__":
    main()
