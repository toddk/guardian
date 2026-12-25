"""Interpret a complete comparison from one diagnostic round."""
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Connection, text

from guardian.config import Live, Settings
from guardian.engine import OPEN_AFTER, Evidence, Rule, evaluate

DNS = ("router_udp", "router_tcp", "public_udp", "public_tcp")
KINDS = (*DNS, "direct_https")
POLICY = {"ede_blocked", "ede_filtered", "ede_censored", "ede_prohibited"}
DENIAL = {"timeout", "refused", "dns_refused"}
ADVICE = ("Check parental controls, scheduled access, firewall rules and resolver health. "
          "Compare another device. These checks only describe the Pi's connection.")


@dataclass(frozen=True)
class Assessment:
    signal: bool | None
    summary: str
    confidence: str = "low"


def assess(samples: list[Evidence]) -> Assessment:
    by_kind = {s["probe_type"]: s for s in samples}
    if not all(k in by_kind for k in KINDS):
        return Assessment(None, "Waiting for a complete comparison")
    dns = [by_kind[k] for k in DNS]
    if any(s["error_code"] in POLICY for s in dns):
        return Assessment(True, "DNS response reports a policy restriction", "medium")
    ok = [s["status"] == "ok" for s in dns]
    if all(ok):
        return Assessment(False, "Both resolvers answered over UDP and TCP")
    denied = [s["error_code"] in DENIAL for s in dns]
    if all(denied):
        if by_kind["direct_https"]["status"] == "ok":
            return Assessment(True, "Possible DNS restriction while direct HTTPS works")
        return Assessment(None, "DNS and direct HTTPS failed. Cause uncertain.")
    for index, protocol in enumerate(("UDP", "TCP")):
        if denied[index] and denied[index+2] and ok[1-index] and ok[3-index]:
            return Assessment(True, f"Possible {protocol} DNS restriction across both resolvers")
    if all(denied[2:]) and all(ok[:2]):
        return Assessment(True, "Public DNS unavailable while router DNS works")
    if all(denied[:2]) and all(ok[2:]):
        return Assessment(None, "Only router DNS failed. Check whether the gateway provides DNS.")
    return Assessment(None, "Mixed DNS results. Insufficient evidence of filtering.")


def scope_key(scope: Live) -> str:
    return json.dumps([scope.interface, str(scope.gateway), str(scope.resolver),
                       scope.allowed_hosts[0], scope.restriction_control])


def recurring_days(db: Connection, key: str, summary: str, now: float, timezone: str) -> int:
    """Count distinct local dates with openings within 30 minutes of this time of day."""
    try:
        zone = ZoneInfo(timezone) if timezone else UTC
    except (ValueError, ZoneInfoNotFoundError):
        zone = UTC
    current = datetime.fromtimestamp(now, zone)
    dates = {current.date()}
    for timestamp in db.scalars(text("""
        SELECT opened_at FROM incidents WHERE dedupe_key=:key AND opened_at BETWEEN :since AND :now
        AND state!='observed' AND summary=:summary ORDER BY opened_at DESC LIMIT 256
    """), {"key": key, "summary": summary, "since": now - 14*86400, "now": now}):
        other = datetime.fromtimestamp(timestamp, zone)
        minutes = abs((other.hour-current.hour)*60 + other.minute-current.minute)
        if min(minutes, 1440-minutes) <= 30:
            dates.add(other.date())
    return len(dates)


def check_restrictions(db: Connection, settings: Settings, now: float, batch: list[Evidence]) -> None:
    scope = settings.live
    key = scope_key(scope) if scope and scope.restriction_control else ""
    rule_key = "restriction:" + key
    params = {"key": rule_key, "now": now}
    # Retire superseded comparisons without claiming a recovery.
    db.execute(text("""
        DELETE FROM rule_state WHERE key LIKE 'restriction:%' AND key!=:key
    """), params)
    db.execute(text("""
        UPDATE incidents SET state='observed', updated_at=:now,
            recommended_action='Comparison disabled or changed. Recovery was not verified.'
        WHERE state='open' AND dedupe_key LIKE 'restriction:%' AND dedupe_key!=:key
    """), params)
    if not scope or not key:
        db.execute(text("DELETE FROM collectors WHERE job='restriction'"))
        db.execute(text("DELETE FROM rule_state WHERE key='stale_collector:restriction'"))
        db.execute(text("""
            UPDATE incidents SET state='observed', updated_at=:now
            WHERE state='open' AND dedupe_key='stale_collector:restriction'
        """), params)
        return
    samples = [s for s in batch if s["probe_type"] in KINDS]
    result = assess(samples)
    advice = ADVICE
    if result.signal:
        # Different failure patterns cannot share a streak.
        raw = db.scalar(text("SELECT batches FROM rule_state WHERE key=:key"), params)
        pending = json.loads(raw) if raw else []
        if pending and assess(pending[-1]).summary != result.summary:
            db.execute(text("DELETE FROM rule_state WHERE key=:key"), params)
        elif len(pending) == OPEN_AFTER - 1:
            days = recurring_days(db, rule_key, result.summary, now, settings.timezone)
            if days >= 3:
                samples[0] = {**samples[0], "recurring_days": days}
                advice = (f"Similar opening times on {days} days within the past two weeks. "
                          "A schedule is possible. " + advice)
        for kind, target, job, resolver in (
            ("gateway", str(scope.gateway), "gateway", None),
            ("https", scope.allowed_hosts[0], "external", str(scope.resolver)),
        ):
            recent = db.execute(text("""
                SELECT id AS record_id, timestamp, probe_type, target, vantage, resolver, status,
                       latency_ms, error_code, 'probe' AS source FROM probe_results
                WHERE probe_type=:kind AND target=:target AND vantage=:interface
                  AND resolver IS :resolver AND timestamp BETWEEN :start AND :now
                ORDER BY timestamp DESC,id DESC LIMIT 1
            """), {"kind": kind, "target": target, "interface": scope.interface, "resolver": resolver,
                   "start": now-min(300, settings.freshness_limit(job, 1)), "now": now}).mappings().first()
            if recent:
                samples.append(dict(recent))
    rule = Rule("restriction", key, result.summary, advice, result.confidence)
    evaluate(db, "restriction", rule, now, result.signal, samples, OPEN_AFTER)
