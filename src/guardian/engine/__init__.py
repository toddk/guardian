"""Rules run inside the same write transaction as the evidence they evaluate."""

import json
from dataclasses import asdict, dataclass
from math import ceil
from statistics import median
from typing import Any

from sqlalchemy import Connection, text

from guardian.collectors import Neighbor, Probe
from guardian.config import Settings

WINDOW = 60
MIN_SAMPLES = 20
OPEN_AFTER = 3
RECOVER_AFTER = 2
Evidence = dict[str, Any]


@dataclass(frozen=True)
class Rule:
    kind: str
    scope: str
    summary: str
    action: str
    confidence: str = "medium"

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.scope}"


def record(db: Connection, rule: Rule, now: float, evidence: list[Evidence],
           observed: bool = False) -> int:
    params = {
        "kind": rule.kind, "severity": "info" if observed else "warning", "now": now,
        "key": rule.key, "evidence": json.dumps(evidence), "summary": rule.summary,
        "action": rule.action, "confidence": rule.confidence,
        "state": "observed" if observed else "open",
    }
    event_id = db.execute(text("""
        INSERT INTO network_events(type,severity,timestamp,dedupe_key,evidence_refs)
        VALUES (:kind,:severity,:now,:key,:evidence) RETURNING id
    """), params).scalar_one()
    return db.execute(text("""
        INSERT INTO incidents(event_id,dedupe_key,state,opened_at,updated_at,summary,
                              confidence,recommended_action)
        VALUES (:event,:key,:state,:now,:now,:summary,:confidence,:action)
        RETURNING id
    """), {**params, "event": event_id}).scalar_one()


def evaluate(db: Connection, job: str, rule: Rule, now: float, failed: bool | None,
             evidence: list[Evidence], threshold: int = OPEN_AFTER) -> None:
    """Count batches, never endpoints. Inconclusive readings break either streak."""
    key = {"key": rule.key}
    active = db.scalar(text("""
        SELECT id FROM incidents WHERE dedupe_key=:key AND state='open'
    """), key)
    row = db.execute(text("SELECT * FROM rule_state WHERE key=:key"), key).first()
    if row and row.updated_at >= now:
        return
    if failed is None or (active is not None) == failed:
        if row:
            db.execute(text("DELETE FROM rule_state WHERE key=:key"), key)
        return

    batches = json.loads(row.batches) if row else []
    batches.append(evidence)
    if len(batches) < (threshold if failed else RECOVER_AFTER):
        db.execute(text("""
            INSERT INTO rule_state(key,job,updated_at,batches) VALUES (:key,:job,:now,:data)
            ON CONFLICT(key) DO UPDATE SET updated_at=:now, batches=:data
        """), {**key, "job": job, "now": now, "data": json.dumps(batches)})
        return

    samples = [sample for batch in batches for sample in batch]
    if failed:
        record(db, rule, now, samples)
    else:
        db.execute(text("""
            UPDATE incidents SET state='recovered', updated_at=:now, evidence_refs=:samples
            WHERE id=:id
        """), {"now": now, "samples": json.dumps(samples), "id": active})
    db.execute(text("DELETE FROM rule_state WHERE key=:key"), key)


def new_device(db: Connection, device_id: int, observation: int, now: float, item: Neighbor) -> None:
    rule = Rule("new_device", str(device_id), f"First observation of {item.name} ({item.ip})",
                "Check the device inventory. A new address alone does not indicate a threat.")
    record(db, rule, now, [{
        "source": item.source, "record_id": observation, "timestamp": now,
        "target": item.ip, "vantage": item.interface, "status": "observed",
        "device_id": device_id, "mac": item.mac,
    }], observed=True)


def check_collectors(db: Connection, settings: Settings, now: float, job: str, status: str) -> None:
    collectors = {row.job: row for row in db.execute(text("SELECT * FROM collectors"))}
    for name in settings.intervals:
        row = collectors.get(name)
        if name == "inventory" and settings.live and not settings.live.discovery:
            continue
        rule = Rule("stale_collector", name, f"{name.capitalize()} collection delayed",
                    "Check the worker logs and the most recent completed collection.", "high")
        if row is None or row.completed_at is None:
            if name == job:
                # No heartbeat exists yet. Count actual failed attempts only.
                evaluate(db, job, rule, now, status == "error", [{
                    "source": "collector", "timestamp": now, "target": job,
                    "status": "error" if status == "error" else "completed",
                }])
            continue
        late = now - row.completed_at > settings.freshness_limit(name, row.retry_factor)
        if late:
            # A long gap cannot join two runs of apparently consecutive samples.
            db.execute(text("DELETE FROM rule_state WHERE job=:job AND key!=:key"),
                       {"job": name, "key": rule.key})
            evaluate(db, name, rule, now, True, [{
                "source": "collector", "timestamp": now, "target": name,
                "status": "stale", "last_completed": row.completed_at,
            }], threshold=1)
        if name == job:
            evaluate(db, job, rule, now, None if status == "error" else False, [{
                "source": "collector", "timestamp": now, "target": job, "status": "completed",
            }])


def latency(db: Connection, job: str, now: float, sample: Evidence) -> None:
    kind, target = sample["probe_type"], sample["target"]
    scope = json.dumps([kind, target, sample["vantage"], sample["resolver"]])
    rule = Rule("latency", scope, f"Sustained {kind.upper()} latency increase for {target}",
                "Compare the measured times with the baseline and other targets.")
    value = sample["latency_ms"]
    if value is None or sample["status"] != "ok":
        evaluate(db, job, rule, now, None, [])
        return
    # Keep the comparison stable through a spike and the recovery period.
    baseline = db.execute(text("SELECT * FROM baselines WHERE key=:key"),
                          {"key": scope}).first()
    threshold = None
    elevated = None
    evidence = sample.copy()
    if baseline and baseline.median is not None:
        threshold = max(2 * baseline.median, baseline.median + 10, baseline.p95)
        elevated = value > threshold
        evidence.update(median_ms=baseline.median, p95_ms=baseline.p95,
                        sample_count=baseline.sample_count, threshold_ms=threshold)
    evaluate(db, job, rule, now, elevated, [evidence])
    if elevated or (threshold is not None and db.scalar(text("""
        SELECT id FROM incidents WHERE state='open' AND dedupe_key=:key
    """), {"key": rule.key})):
        return
    values = sorted(db.scalars(text("""
        SELECT latency_ms FROM probe_results WHERE probe_type=:probe_type AND target=:target
          AND vantage=:vantage AND resolver IS :resolver AND status='ok' AND latency_ms IS NOT NULL
          AND (:ceiling IS NULL OR latency_ms<=:ceiling)
        ORDER BY timestamp DESC, id DESC LIMIT :size
    """), {**sample, "size": WINDOW, "ceiling": threshold}))
    count = len(values)
    ready = count >= MIN_SAMPLES
    db.execute(text("""
        INSERT INTO baselines VALUES
        (:key,:probe_type,:target,:vantage,:resolver,:count,:median,:p95,:timestamp)
        ON CONFLICT(key) DO UPDATE SET sample_count=:count, median=:median,
            p95=:p95, updated_at=:timestamp
    """), {**sample, "key": scope, "count": count, "median": median(values) if ready else None,
           "p95": values[ceil(count * .95) - 1] if ready else None})


def check_probes(db: Connection, job: str, now: float, batch: list[Evidence]) -> None:
    for sample in batch:
        latency(db, job, now, sample)
    for kind in ("gateway", "dns", "https"):
        group = [s for s in batch if s["probe_type"] == kind]
        if not group:
            continue
        scope = json.dumps(sorted((s["target"], s["vantage"], s["resolver"]) for s in group))
        failures = [s for s in group if s["status"] == "error" and s["error_code"] != "nxdomain"]
        failed = True if failures else False if all(s["status"] == "ok" for s in group) else None
        evidence = group
        if kind == "gateway":
            local = any((s["error_code"] or "").startswith("ping_") for s in failures)
            summary = "Gateway ping could not run" if local else "Repeated gateway probe failures"
            rule = Rule(kind, scope, summary,
                        "Check the worker's ping installation and permissions." if local else
                        "Compare DNS and HTTPS results. ICMP alone cannot establish an outage.")
        elif kind == "dns":
            peers = [s for s in batch if s["probe_type"] == "https" and s["status"] == "ok"]
            evidence = group + peers
            summary = "DNS failures with a healthy HTTPS peer" if peers else "Repeated DNS failures"
            rule = Rule(kind, scope, summary,
                        "Check the affected names and resolver. Another HTTPS check succeeded."
                        if peers else "Check the resolver and gateway. Insufficient evidence to "
                        "distinguish a DNS issue from a wider connectivity problem.",
                        "medium" if peers else "low")
        else:
            rule = Rule("external", scope, "Repeated external HTTPS failures",
                        "Compare the affected endpoints and errors before inferring a wider outage.")
        evaluate(db, job, rule, now, failed, evidence)


def probe_evidence(record_id: int, now: float, probe: Probe) -> Evidence:
    return {**asdict(probe), "source": "probe", "record_id": record_id, "timestamp": now}
