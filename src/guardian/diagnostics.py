"""Time-aligned device troubleshooting using only local, recorded evidence."""
from collections.abc import Sequence
from datetime import datetime
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Connection, Row, text

from guardian.config import Settings


class EvidenceUnavailable(LookupError):
    pass


class Evidence(BaseModel):
    source: str
    service_id: int | None = None
    record_id: int | None = None
    timestamp: datetime
    target: str
    status: str
    probe_type: str | None = None
    vantage: str | None = None
    resolver: str | None = None
    latency_ms: float | None = None
    error_code: str | None = None
    median_ms: float | None = None
    p95_ms: float | None = None
    sample_count: int | None = None
    threshold_ms: float | None = None
    device_id: int | None = None
    mac: str | None = None
    last_completed: datetime | None = None
    previous_ip: str | None = None
    related_type: str | None = None


class Report(BaseModel):
    device_id: int
    check_id: int | None
    compared_at: datetime
    summary: str
    confidence: Literal["low", "medium"]
    next_steps: list[str]
    limitations: list[str]
    evidence: list[Evidence]


def network_samples(db: Connection, settings: Settings, device_interface: str, at: float) -> list[Evidence]:
    """Compare only the configured targets, resolver and interface, never future readings."""
    scope = settings.live
    interface = scope.interface if scope else "demo0"
    gateway = str(scope.gateway) if scope else "192.0.2.1"
    resolver = str(scope.resolver) if scope else "198.51.100.1"
    hosts = scope.allowed_hosts if scope else ("north.example", "south.example")
    targets = [("gateway", gateway)] + [(kind, host) for host in hosts for kind in ("dns", "https")]
    result = []
    for kind, target in targets:
        job = "gateway" if kind == "gateway" else "external"
        start = at - min(300.0, settings.freshness_limit(job, 1))
        row = db.execute(text("""
            SELECT id AS record_id,timestamp,probe_type,target,vantage,resolver,status,
                   latency_ms,error_code FROM probe_results
            WHERE probe_type=:kind AND target=:target AND vantage=:interface
              AND vantage=:device_interface
              AND resolver IS :resolver AND timestamp BETWEEN :start AND :at
            ORDER BY timestamp DESC,id DESC LIMIT 1
        """), {"kind": kind, "target": target, "interface": interface,
               "device_interface": device_interface,
               "resolver": None if kind == "gateway" else resolver, "start": start, "at": at}
        ).mappings().first()
        if row:
            result.append(Evidence.model_validate({"source": "probe", **row}))
        else:
            result.append(Evidence.model_validate({
                "source": "probe", "timestamp": at, "probe_type": kind,
                "target": target, "status": "missing", "vantage": interface,
            }))
    return result


def related(db: Connection, device_id: int, interface: str, at: float) -> list[Evidence]:
    params = {"device": device_id, "interface": interface, "at": at, "since": at - 3600}
    # Incidents overlap when their opening precedes the check and their end
    # follows the start of the lookback. Don't disclose a subsequent recovery.
    rows = db.execute(text("""
        SELECT i.id, i.opened_at, i.updated_at, i.state, e.type
        FROM incidents i JOIN network_events e ON e.id=i.event_id
        WHERE i.opened_at<=:at AND (i.state='open' OR i.updated_at>=:since)
          AND (i.dedupe_key='device_reachability:'||:device OR
               (e.type IN ('gateway','dns','external','latency','stale_collector','restriction')
                AND (e.type='stale_collector' OR
                     json_extract(e.evidence_refs,'$[0].vantage')=:interface)))
        ORDER BY (i.state='open' OR i.updated_at>:at) DESC,i.opened_at DESC,i.id DESC LIMIT 8
    """), params)
    return [Evidence.model_validate({
        "source": "incident", "record_id": row.id, "timestamp": row.opened_at,
        "target": row.type, "related_type": row.type,
        "status": row.state if row.updated_at <= at else "open",
    }) for row in rows]


def assess(checks: list[Evidence], network: list[Evidence], peers: list[Evidence],
           incidents: list[Evidence], changed: bool, max_gap: float,
           unavailable: str | None) -> tuple[str, list[str], list[str], bool]:
    limits = [
        "The Pi cannot verify this device’s Wi-Fi, DNS settings or application session.",
        "A missed ping can reflect sleep or filtering. Coincident failures do not prove a cause.",
    ]
    steps = []
    if changed:
        steps.append("Confirm the current IP and MAC on the device before troubleshooting its old address.")
    missing = any(p.status == "missing" for p in network)
    if missing:
        limits.append("Some configured probes have no recent sample at the comparison time.")
    if unavailable:
        steps.append("Enable monitoring for this device and check the inventory collector’s last run.")
        return unavailable, steps, limits, False
    current = checks[0]
    if current.status == "unknown":
        steps.append("Check the address assignment and the inventory worker for local errors.")
        return "Guardian could not confirm the device check.", steps, limits, False

    gateway = network[0]
    dns_errors = [p for p in network if p.probe_type == "dns" and p.status == "error"]
    https_errors = [p for p in network if p.probe_type == "https" and p.status == "error"]
    https_ok = any(p.probe_type == "https" and p.status == "ok" for p in network)
    peer_misses = sum(p.status == "error" for p in peers)
    if not peers:
        limits.append("No other monitored device was checked in this round.")
    ongoing = next((i for i in incidents if i.status == "open"
                    and i.related_type != "device_reachability"), None)
    if any(i.related_type == "restriction" for i in incidents):
        limits.append("A DNS restriction signal on the Pi cannot establish filtering on this device.")
    if ongoing:
        steps.append(f"Review network incident #{ongoing.record_id} open at the time of this check.")
    if gateway.status == "error":
        if (gateway.error_code or "").startswith("ping_"):
            steps.append("Check the Pi’s ping installation and permissions.")
        else:
            steps.append("Compare the gateway result with other devices and check the Pi’s network link.")
    if dns_errors:
        steps.append("Compare DNS results by hostname. Check the resolver and the affected names.")
    if https_errors:
        steps.append("Compare the affected HTTPS service from another device on the same network.")
    if peer_misses:
        steps.append("Check whether the other devices with missed replies share a Wi-Fi access point.")
    if current.status == "error":
        steps.append("Wake the device, verify its network connection and retry the application.")
    else:
        steps.append("If the app still fails, check its error message and service status from another device.")

    if gateway.status == "error" and (gateway.error_code or "").startswith("ping_"):
        return "The Pi had trouble running ping. Device reachability is uncertain.", steps, limits, False
    if dns_errors and all(p.error_code == "nxdomain" for p in dns_errors):
        return "A configured hostname did not resolve. This alone cannot establish an outage.", steps, limits, False
    if dns_errors:
        message = ("DNS failed for some names while another HTTPS check succeeded." if https_ok else
                   "The Pi also saw DNS failures. Check name resolution and the upstream connection.")
        return message, steps, limits, False
    if https_errors:
        message = ("Some HTTPS checks failed while another succeeded." if https_ok else
                   "The Pi also saw HTTPS failures. Shared connectivity or service trouble is possible.")
        return message, steps, limits, False
    if gateway.status == "error":
        return "The gateway also missed a ping. Compare the external checks.", steps, limits, False
    if current.status == "ok":
        return "The device replied to the Pi at the selected check.", steps, limits, True
    if peer_misses:
        return "Multiple monitored devices missed replies in the same round.", steps, limits, False
    if not all(p.status == "ok" for p in network):
        return "The device missed a reply. Network evidence is incomplete.", steps, limits, False
    if ongoing:
        return "A network incident was still open despite the latest successful probes.", steps, limits, False
    prior = False
    for newer, older in pairwise(checks):
        gap = (newer.timestamp - older.timestamp).total_seconds()
        if older.target != current.target or gap > max_gap:
            break
        if older.status == "ok":
            prior = True
            break
    repeated = len(checks) >= 3 and all(
        c.status == "error" and c.target == current.target for c in checks[:3]
    )
    if not prior:
        limits.append("No recent reply at this address was confirmed during continuous monitoring.")
    if prior and repeated and not changed and peers and all(p.status == "ok" for p in peers):
        return "Repeated misses appear isolated to this device among the checks compared.", steps, limits, True
    return "The device missed a reply while the Pi’s network checks succeeded.", steps, limits, False


def diagnose(db: Connection, config: Settings, device_id: int, now: float,
             check_id: int | None = None) -> Report:
    if not 0 < device_id < 2**63:
        raise EvidenceUnavailable("device_not_found")
    device = db.execute(text("""
        SELECT monitored,monitor_since,interface FROM devices WHERE id=:id
    """), {"id": device_id}).first()
    if not device:
        raise EvidenceUnavailable("device_not_found")
    max_gap = config.freshness_limit("inventory", 1)
    unavailable = None
    selected = now
    if check_id is not None:
        selected = db.scalar(text("""
            SELECT checked_at FROM device_checks WHERE id=:check AND device_id=:device
            AND checked_at<=:now
        """), {"check": check_id, "device": device_id, "now": now})
        if selected is None:
            raise EvidenceUnavailable("device_check_not_found")
    elif not config.monitoring or not device.monitored:
        unavailable = "Device monitoring is off. Cached observations cannot confirm connectivity."
    else:
        selected = db.scalar(text("""
            SELECT max(checked_at) FROM device_checks WHERE device_id=:device
            AND checked_at BETWEEN :since AND :now
        """), {"device": device_id, "since": device.monitor_since, "now": now})
        if selected is None:
            unavailable = "No recent device check is available."
        elif now - selected > max_gap:
            unavailable = "Device checks are delayed. The last result may be stale."

    at = now if unavailable else selected
    rows: Sequence[Row] = ()
    if not unavailable:
        # Never combine a newly enabled watch with earlier monitoring sessions.
        since = device.monitor_since
        if since is None or since > at:
            since = db.scalar(text("""
                SELECT max(changed_at) FROM device_changes
                WHERE device_id=:device AND monitored=0 AND changed_at<=:at
            """), {"device": device_id, "at": at})
        rows = db.execute(text("""
            SELECT id,checked_at,ip,status,reason FROM device_checks
            WHERE device_id=:device AND checked_at BETWEEN :start AND :at
            ORDER BY checked_at DESC LIMIT 12
        """), {"device": device_id, "at": at, "start": max(at-86400, since or 0)}).all()
    checks = [Evidence.model_validate({
        "source": "device_check", "record_id": r.id, "timestamp": r.checked_at,
        "probe_type": "device_reachability", "target": r.ip, "device_id": device_id,
        "status": "error" if r.status == "timeout" else r.status,
        "error_code": "timeout" if r.status == "timeout" else r.reason,
    }) for r in rows]
    peers = []
    if checks:
        others = db.execute(text("""
            SELECT c.id,c.status,c.reason FROM device_checks c JOIN devices d ON c.device_id=d.id
            WHERE c.device_id!=:device AND c.checked_at=:at AND d.interface=:interface
              AND c.ip!=:ip ORDER BY c.id LIMIT 7
        """), {"device": device_id, "at": at, "interface": device.interface, "ip": checks[0].target})
        peers = [Evidence.model_validate({
            "source": "peer", "record_id": r.id, "timestamp": at, "probe_type": "peer",
            "target": f"Peer {i}", "status": "error" if r.status == "timeout" else r.status,
            "error_code": "timeout" if r.status == "timeout" else r.reason,
        }) for i, r in enumerate(others, 1)]

    changes = db.execute(text("""
        WITH recent AS (
            SELECT id,observed_at,ip FROM device_observations
            WHERE device_id=:device AND observed_at BETWEEN :start AND :at
            UNION ALL
            SELECT id,observed_at,ip FROM device_observations WHERE id=(
                SELECT id FROM device_observations WHERE device_id=:device AND observed_at<:start
                ORDER BY observed_at DESC,id DESC LIMIT 1
            )
        )
        SELECT * FROM (
            SELECT *,lag(ip) OVER (ORDER BY observed_at,id) AS previous_ip FROM recent
        ) WHERE previous_ip!=ip ORDER BY observed_at DESC,id DESC LIMIT 3
    """), {"device": device_id, "start": at-86400, "at": at})
    addresses = [Evidence.model_validate({
        "source": "address_change", "record_id": r.id, "timestamp": r.observed_at,
        "device_id": device_id, "target": r.ip, "previous_ip": r.previous_ip, "status": "observed",
    }) for r in changes]
    network = network_samples(db, config, device.interface, at)
    incidents = related(db, device_id, device.interface, at)
    services = [Evidence.model_validate({
        "source": "service", "service_id": r.service_id, "record_id": r.id, "timestamp": r.checked,
        "target": f"{r.name} · {r.source}", "probe_type": "service", "status": r.status,
    }) for r in db.execute(text("""
        SELECT c.*,json_extract(s.config,'$.name') AS name FROM service_devices d
        JOIN services s ON s.id=d.service_id JOIN service_checks c ON c.service_id=s.id
        WHERE d.device_id=:device AND d.linked_at<=:at AND s.changed<=:at AND c.id IN (
            SELECT max(id) FROM service_checks WHERE service_id=s.id
            AND checked BETWEEN :at-json_extract(s.config,'$.minutes')*120-60 AND :at
            GROUP BY source
        ) ORDER BY c.checked DESC LIMIT 8
    """), {"device": device_id, "at": at})]
    summary, steps, limits, medium = assess(
        checks, network, peers, incidents, bool(addresses), max_gap, unavailable
    )
    if any(s.status in ("degraded", "partial_outage", "major_outage") for s in services):
        steps.insert(0, "A linked service reported disruption. Check the affected features and "
                     "timing before changing your network.")
        limits.append("A provider incident can coexist with a local issue.")
    return Report.model_validate({
        "device_id": device_id, "check_id": checks[0].record_id if checks else None,
        "compared_at": at, "summary": summary, "confidence": "medium" if medium else "low",
        "next_steps": steps, "limitations": limits,
        "evidence": [*checks, *network, *peers, *addresses, *incidents, *services],
    })
