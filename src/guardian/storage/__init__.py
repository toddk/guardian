import sqlite3
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import Engine, URL, create_engine, event, text

from guardian.collectors import Neighbor, Probe


def database(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))

    @event.listens_for(engine, "connect")
    def setup(db: sqlite3.Connection, _: object) -> None:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")

    return engine


def persist(engine: Engine, job: str, now: float, records: Iterable[Neighbor | Probe],
            status: str = "ok", retry_factor: int = 1) -> None:
    with engine.begin() as db:
        for item in records:
            params = {**asdict(item), "now": now}
            if isinstance(item, Probe):
                db.execute(text("""
                    INSERT INTO probe_results
                    (timestamp, probe_type, target, vantage, resolver, status, latency_ms, error_code)
                    VALUES (:now,:probe_type,:target,:vantage,:resolver,:status,:latency_ms,:error_code)
                """), params)
            else:
                device_id = db.execute(text("""
                    INSERT INTO devices(display_name, interface, mac, first_seen, last_seen)
                    VALUES (:name,:interface,:mac,:now,:now)
                    ON CONFLICT(interface,mac) DO UPDATE SET last_seen=:now RETURNING id
                """), params).scalar_one()
                db.execute(text("""
                    INSERT INTO device_observations
                    (device_id, observed_at, interface, ip, mac, source, confidence)
                    VALUES (:id,:now,:interface,:ip,:mac,:source,'medium')
                """), {**params, "id": device_id})
        db.execute(text("""
            INSERT INTO collectors(job, attempted_at, completed_at, status, retry_factor)
            VALUES (:job,:now,:completed,:status,:factor)
            ON CONFLICT(job) DO UPDATE SET attempted_at=:now, status=:status, retry_factor=:factor,
                completed_at=coalesce(:completed, collectors.completed_at)
        """), {"job": job, "now": now, "completed": None if status == "error" else now,
               "status": status, "factor": retry_factor})
