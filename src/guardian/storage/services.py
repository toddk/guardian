import asyncio
import logging
import random
import time

from sqlalchemy import Engine, text

from guardian.config import Settings
from guardian.engine import Rule, evaluate
from guardian.services import BAD, Adapter, Monitor, Reading, request, sample


def save(engine: Engine, service: int, changed: float, config: Monitor,
         readings: list[Reading], now: float) -> None:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        row = db.execute(text("SELECT * FROM services WHERE id=:id AND changed=:changed"),
                         {"id": service, "changed": changed}).first()
        if not row:
            return
        retry = any(r.status in ("unknown", "failed") and not r.notice_only for r in readings)
        failures = min(3, row.failures+1) if retry else 0
        due = now + config.minutes*60*2**failures*random.uniform(1, 1.05)
        db.execute(text("UPDATE services SET due=:due,failures=:n WHERE id=:id"),
                   {"due": due, "n": failures, "id": service})
        for r in readings:
            params = {**r.model_dump(), "id": service, "now": now}
            check = db.scalar(text("""
                INSERT INTO service_checks(service_id,checked,source,status,detail,latency_ms,code)
                VALUES (:id,:now,:source,:status,:detail,:latency_ms,:code) RETURNING id
            """), params)
            website = r.source == "website"
            rule = Rule("service", f"{service}:{r.source}",
                        config.name + (" · Repeated website check failures" if website else
                                       f" · {r.source} reported disruption"),
                        "Compare provider reports with local checks. A website check alone cannot "
                        "confirm an outage.", "low" if website else "medium")
            failed = None if r.status in ("unknown", "maintenance", "stale") else r.status in BAD
            if now - row.due > config.minutes*120:
                db.execute(text("DELETE FROM rule_state WHERE key=:key"), {"key": rule.key})
            evaluate(db, "services", rule, now, failed, [{
                "source": r.source, "timestamp": now, "record_id": check, "target": config.name,
                "service_id": service,
                "status": r.status, "probe_type": "service", "latency_ms": r.latency_ms,
            }], threshold=3 if website else 1)


async def poll(engine: Engine, settings: Settings, adapter: Adapter = request) -> None:
    try:
        with engine.connect() as db:
            rows = db.execute(text("""
                SELECT * FROM services WHERE due<=:now ORDER BY due,id LIMIT 3
            """), {"now": time.time()}).all()

        async def check(service: int, changed: float, raw: str) -> None:
            config = Monitor.model_validate_json(raw)
            readings = []
            for source in config.sources():
                # An operator may revoke the second destination while the first is in flight.
                with engine.connect() as db:
                    if not db.scalar(text("SELECT 1 FROM services WHERE id=:id AND changed=:version"),
                                     {"id": service, "version": changed}):
                        return
                readings.append(await sample(config, source, settings, adapter))
            save(engine, service, changed, config, readings, time.time())

        results = await asyncio.gather(*(check(row.id, row.changed, row.config) for row in rows),
                                       return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logging.getLogger(__name__).error("Service check failed (%s)", type(result).__name__)
    except Exception as error:  # noqa: BLE001 - optional work cannot cancel core probes
        logging.getLogger(__name__).error("Service monitoring unavailable (%s)", type(error).__name__)
