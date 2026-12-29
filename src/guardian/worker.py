import asyncio
import fcntl
import logging
import random
import time

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from guardian.adapters import REGISTRY
from guardian.adapters.runtime import collect as collect_adapter
from guardian.agent.worker import consume
from guardian.collectors import Collector, Probe, Watch
from guardian.collectors.fixture import Fixtures
from guardian.collectors.live import LiveCollector
from guardian.config import Settings, load
from guardian.preferences import effective
from guardian.storage import database, persist
from guardian.storage.devices import watches
from guardian.storage.retention import expire
from guardian.storage.services import poll

logger = logging.getLogger(__name__)


async def run_once(engine: Engine, collector: Collector, job: str,
                   failures: int = 0, settings: Settings | None = None) -> bool:
    retry = 2 ** min(3, failures + 1)
    try:
        batch = await collector.collect(job)
    except (OSError, RuntimeError, ValueError, SQLAlchemyError) as error:
        logger.error("Collector %s failed (%s)", job, type(error).__name__)
        persist(engine, job, time.time(), [], "error", retry, settings)
        return False
    failed = any(isinstance(item, Probe) and item.status == "error" for item in batch)
    persist(engine, job, time.time(), batch, "degraded" if failed else "ok",
            retry if failed else 1, settings)
    return not failed


def scheduled_intervals(settings: Settings) -> dict[str, int]:
    intervals = settings.intervals
    if settings.live and not settings.live.discovery:
        del intervals["inventory"]
    for key in settings.integrations:
        intervals["adapter:" + key] = REGISTRY[key].descriptor.interval
    return intervals


async def schedule(settings: Settings, engine: Engine, collector: Collector,
                   tasks: asyncio.TaskGroup | None = None) -> None:
    base = settings
    intervals = scheduled_intervals(settings)
    due = dict.fromkeys(intervals, 0.0)
    failures = dict.fromkeys(intervals, 0)
    maintenance_due = 0.0
    service_due = 0.0 if tasks else float("inf")
    active: asyncio.Task[None] | None = None
    while True:
        job = min(due, key=due.__getitem__)
        await asyncio.sleep(max(0.0, min(due[job], maintenance_due, service_due) - time.monotonic()))
        if tasks and time.monotonic() >= service_due:
            updated = effective(engine, base)
            if updated != settings:
                if updated.live != settings.live or updated.timeout_seconds != settings.timeout_seconds:
                    collector = build_collector(updated, engine)
                settings = updated
                intervals = scheduled_intervals(settings)
                now = time.monotonic()
                due = {k: min(due.get(k, now), now + seconds) for k, seconds in intervals.items()}
                failures = {k: failures.get(k, 0) for k in intervals}
                job = min(due, key=due.__getitem__)
            if active is None or active.done():
                active = tasks.create_task(poll(engine, settings))
            service_due = time.monotonic() + 5
        if time.monotonic() >= maintenance_due:
            expire(engine, settings, time.time())
            maintenance_due = time.monotonic() + 3600
        if due[job] > time.monotonic():
            continue
        if job.startswith("adapter:"):
            try:
                success = await collect_adapter(engine, base, REGISTRY[job.removeprefix("adapter:")])
            except SQLAlchemyError:
                logger.error("Could not save integration status")
                success = False
        else:
            success = await run_once(engine, collector, job, failures[job], settings)
        failures[job] = 0 if success else min(3, failures[job] + 1)
        delay = intervals[job] * 2 ** failures[job]
        due[job] = time.monotonic() + delay * random.uniform(0.95, 1.05)


async def serve(settings: Settings, engine: Engine, collector: Collector) -> None:
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(schedule(settings, engine, collector, tasks))
        tasks.create_task(consume(engine, settings))


def build_collector(settings: Settings, engine: Engine) -> Collector:
    def monitored() -> list[Watch]:
        return watches(engine)

    if settings.live:
        return LiveCollector(settings.live, settings.timeout_seconds, monitored)
    return Fixtures(settings.fixture_outage, monitored)


def main() -> None:
    settings = load()
    engine = database(settings.database)
    with settings.database.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Guardian worker already running") from None
        asyncio.run(serve(settings, engine, build_collector(settings, engine)))


if __name__ == "__main__":
    main()
