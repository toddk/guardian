from sqlalchemy import Connection, Engine, text

from guardian.collectors import Check, Neighbor, Watch
from guardian.collectors.discovery import MAX_WATCHES
from guardian.engine import Rule, evaluate, new_device


def watches(engine: Engine) -> list[Watch]:
    with engine.connect() as db:
        rows = db.execute(text("""
            SELECT id,interface,mac,monitor_since,
              (SELECT ip FROM device_observations WHERE device_id=d.id
               ORDER BY observed_at DESC,id DESC LIMIT 1) AS ip
            FROM devices d WHERE monitored=1 ORDER BY id LIMIT :limit
        """), {"limit": MAX_WATCHES})
        return [Watch(row.id, row.interface, row.mac, row.ip, row.monitor_since) for row in rows]


def observe(db: Connection, now: float, item: Neighbor) -> None:
    params = {**vars(item), "now": now}
    device_id = db.execute(text("""
        INSERT INTO devices(display_name,interface,mac,first_seen,last_seen,hostname,vendor_hint)
        VALUES (:name,:interface,:mac,:now,:now,:hostname,:vendor_hint)
        ON CONFLICT(interface,mac) DO NOTHING RETURNING id
    """), params).scalar_one_or_none()
    is_new = device_id is not None
    if device_id is None:
        device_id = db.execute(text("""
            UPDATE devices SET last_seen=:now, hostname=coalesce(:hostname, hostname),
                vendor_hint=coalesce(:vendor_hint, vendor_hint)
            WHERE interface=:interface AND mac=:mac RETURNING id
        """), params).scalar_one()
    observation = db.execute(text("""
        INSERT INTO device_observations
        (device_id, observed_at, interface, ip, mac, source, confidence, hostname)
        VALUES (:id,:now,:interface,:ip,:mac,:source,'medium',:hostname)
        RETURNING id
    """), {**params, "id": device_id}).scalar_one()
    if is_new:
        new_device(db, device_id, observation, now, item)


def availability(db: Connection, now: float, check: Check) -> None:
    watch = check.watch
    params = {"id": watch.device_id, "since": watch.since, "now": now, "ip": check.ip,
              "status": check.status, "reason": check.reason}
    # The operator may have stopped or restarted monitoring during the network check.
    device = db.execute(text("""
        SELECT display_name FROM devices WHERE id=:id AND monitored=1 AND monitor_since=:since
    """), params).first()
    if device is None:
        return
    previous = db.execute(text("""
        SELECT ip,checked_at FROM device_checks WHERE device_id=:id AND checked_at>=:since
        ORDER BY checked_at DESC LIMIT 1
    """), params).first()
    if previous and previous.checked_at >= now:
        return
    record = db.execute(text("""
        INSERT INTO device_checks(device_id,checked_at,ip,status,reason)
        VALUES (:id,:now,:ip,:status,:reason) RETURNING id
    """), params).scalar_one()
    rule = Rule("device_reachability", str(watch.device_id),
                f"Repeated missed replies from {device.display_name} ({check.ip})",
                "Check power, sleep settings and the current address. The device may filter ping.",
                "low")
    if previous and previous.ip != check.ip:
        db.execute(text("DELETE FROM rule_state WHERE key=:key"), {"key": rule.key})
    failed: bool | None = None
    if check.status == "ok":
        failed = False
    elif check.status == "timeout" and db.scalar(text("""
        SELECT 1 FROM device_checks WHERE device_id=:id AND ip=:ip
            AND status='ok' AND checked_at>=:since LIMIT 1
    """), params):
        failed = True
    evaluate(db, "inventory", rule, now, failed, [{
        "source": "device_check", "record_id": record, "timestamp": now, "target": check.ip,
        "device_id": watch.device_id, "vantage": watch.interface, "probe_type": rule.kind,
        "status": "error" if failed else "ok", "error_code": "timeout" if failed else None,
    }])
