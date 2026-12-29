from sqlalchemy import Connection, Engine, text

from guardian.collectors import Probe
from guardian.config import Settings


def aggregate(db: Connection, now: float, probe: Probe) -> None:
    db.execute(text("""
        INSERT INTO hourly_metrics
        VALUES (:hour,:kind,:target,:vantage,:resolver,1,:error,:skipped,:total,:count,:latency)
        ON CONFLICT(hour,probe_type,target,vantage,resolver) DO UPDATE SET
            samples=samples+1, errors=errors+excluded.errors, skipped=skipped+excluded.skipped,
            latency_sum=latency_sum+excluded.latency_sum,
            latency_count=latency_count+excluded.latency_count,
            max_ms=CASE WHEN max_ms IS NULL OR excluded.max_ms>max_ms
                        THEN excluded.max_ms ELSE max_ms END
    """), {
        "hour": int(now // 3600) * 3600, "kind": probe.probe_type, "target": probe.target,
        "vantage": probe.vantage, "resolver": probe.resolver or "",
        "error": int(probe.status == "error"), "skipped": int(probe.status == "skipped"),
        "total": probe.latency_ms or 0, "count": int(probe.latency_ms is not None),
        "latency": probe.latency_ms,
    })


def expire(engine: Engine, settings: Settings, now: float) -> None:
    cutoffs = {
        "raw": now - settings.raw_days * 86400,
        "hour": now - settings.hourly_days * 86400,
        "closed": now - settings.incident_days * 86400,
    }
    with engine.begin() as db:
        db.execute(text("DELETE FROM network_events WHERE type='adapter_sample' AND timestamp < :raw"),
                   cutoffs)
        db.execute(text("DELETE FROM probe_results WHERE timestamp < :raw"), cutoffs)
        # Keep the original reference for an ongoing latency incident, so even
        # an unusually long spike must recover against its pre-incident baseline.
        db.execute(text("""
            DELETE FROM baselines WHERE updated_at < :raw AND NOT EXISTS (
                SELECT 1 FROM incidents WHERE state='open'
                    AND dedupe_key='latency:' || baselines.key
            )
        """), cutoffs)
        db.execute(text("DELETE FROM rule_state WHERE updated_at < :raw"), cutoffs)
        db.execute(text("DELETE FROM device_checks WHERE checked_at < :raw"), cutoffs)
        db.execute(text("DELETE FROM device_changes WHERE changed_at < :closed"), cutoffs)
        db.execute(text("DELETE FROM service_checks WHERE checked < :raw"), cutoffs)
        db.execute(text("DELETE FROM service_changes WHERE changed < :closed"), cutoffs)
        db.execute(text("DELETE FROM admin_events WHERE occurred < :closed"), cutoffs)
        # Inventory still needs each device's last known IP after history expires.
        db.execute(text("""
            DELETE FROM device_observations WHERE observed_at < :raw AND id NOT IN (
                SELECT max(id) FROM device_observations GROUP BY device_id
            )
        """), cutoffs)
        db.execute(text("DELETE FROM hourly_metrics WHERE hour+3600 <= :hour"), cutoffs)
        db.execute(text("""
            DELETE FROM network_events WHERE id IN (
                SELECT event_id FROM incidents WHERE state!='open' AND updated_at < :closed
                  AND NOT EXISTS (SELECT 1 FROM jobs WHERE incident_id=incidents.id
                                  AND status IN ('queued','running','deferred'))
            )
        """), cutoffs)
