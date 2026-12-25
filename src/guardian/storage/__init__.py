import sqlite3
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event, text

from guardian.agent.queue import enqueue
from guardian.collectors import Check, Neighbor, Probe
from guardian.config import Settings
from guardian.engine import check_collectors, check_probes, probe_evidence
from guardian.restrictions import check_restrictions
from guardian.storage.devices import availability, observe
from guardian.storage.retention import aggregate


def database(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def setup(db: sqlite3.Connection, _: object) -> None:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")

    return engine


def persist(engine: Engine, job: str, now: float, records: Iterable[Neighbor | Probe | Check],
            status: str = "ok", retry_factor: int = 1, settings: Settings | None = None) -> None:
    with engine.begin() as db:
        config = settings or Settings()
        auto = config.agent_auto and config.agent_provider != "disabled"
        previous = db.scalar(text("SELECT coalesce(max(id),0) FROM incidents")) if auto else 0
        check_collectors(db, config, now, job, status)
        if status == "error":
            db.execute(text("DELETE FROM rule_state WHERE job=:job AND key NOT LIKE 'stale_collector:%'"),
                       {"job": job})
        batch = []
        for item in records:
            if isinstance(item, Probe):
                params = {**asdict(item), "now": now}
                probe_id = db.execute(text("""
                    INSERT INTO probe_results
                    (timestamp, probe_type, target, vantage, resolver, status, latency_ms, error_code)
                    VALUES (:now,:probe_type,:target,:vantage,:resolver,:status,:latency_ms,:error_code)
                    RETURNING id
                """), params).scalar_one()
                aggregate(db, now, item)
                batch.append(probe_evidence(probe_id, now, item))
            elif isinstance(item, Check):
                availability(db, now, item)
            elif isinstance(item, Neighbor):
                observe(db, now, item)
            else:
                raise TypeError("unknown observation")
        if job == "restriction":
            check_restrictions(db, config, now, batch)
        elif batch:
            check_probes(db, job, now, batch)
        if (job == "external" and "restriction" not in config.intervals
                and db.scalar(text("SELECT 1 FROM collectors WHERE job='restriction'"))):
            check_restrictions(db, config, now, [])
        db.execute(text("""
            INSERT INTO collectors(job, attempted_at, completed_at, status, retry_factor)
            VALUES (:job,:now,:completed,:status,:factor)
            ON CONFLICT(job) DO UPDATE SET attempted_at=:now, status=:status, retry_factor=:factor,
                completed_at=coalesce(:completed, collectors.completed_at)
        """), {"job": job, "now": now, "completed": None if status == "error" else now,
               "status": status, "factor": retry_factor})
        if auto:
            opened = db.scalars(text("""
                SELECT id FROM incidents WHERE id>:previous AND state='open'
            """), {"previous": previous}).all()
            for incident in opened:
                enqueue(db, incident, config.agent_provider, now)
