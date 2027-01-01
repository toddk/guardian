"""The model has no direct access to the database, network or tool registry."""
import asyncio
import json
import re
import time
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from guardian.agent.queue import Claim
from guardian.agent.schema import Decision, Denied, Findings
from guardian.assistant import Snapshot, destination, prior_turns, thread_key
from guardian.collectors import linux
from guardian.collectors.live import LiveCollector, resolve
from guardian.config import Settings
from guardian.diagnostics import EvidenceUnavailable, diagnose
from guardian.restrictions import KINDS as COMPARISONS
from guardian.restrictions import POLICY
from guardian.services import Reading

Record = dict[str, Any]
TOOLS = ("get_device_inventory", "get_device_history", "get_recent_events",
         "get_network_baseline", "get_probe_history", "test_connectivity",
         "resolve_dns", "record_findings", "get_monitored_services", "get_device_services",
         "get_service_status", "get_service_history", "get_service_incidents")
DEVICE_TOOLS = ("get_device_history", "get_device_services")
SERVICE_TOOLS = ("get_service_status", "get_service_history", "get_service_incidents")
ACTIVE = ("test_connectivity", "resolve_dns")
ERRORS = {*POLICY, "dns_refused", "truncated", "no_answer", "timeout", "nxdomain",
          "servfail", "refused", "tls", "dns_failed", "blocked_address",
          "network_error", "resolver_error", "ping_unavailable", "ping_start_failed",
          "ping_missing", "ping_exec_denied"}
KINDS = {*COMPARISONS, "restriction", "gateway", "external", "dns", "https", "new_device",
         "device_reachability", "service",
         "latency", "stale_collector", "device_review", "peer", "address_change"}


def safe_error(value: str | None) -> str | None:
    if not value or value in ERRORS or re.fullmatch(r"http_[45][0-9]{2}", value):
        return value
    return "other"


class Dispatcher:
    def __init__(self, engine: Engine, config: Settings, claim: Claim):
        self.engine = engine
        self.config = config
        self.claim = claim
        self.calls = 0
        self.refs: set[str] = set()
        self.devices: set[int] = set()
        self.services: dict[str, int] = {}
        self.results: list[Record] = []
        self.chat: Record = {}
        scope = config.live
        hosts = scope.allowed_hosts if scope else ("north.example", "south.example")
        self.targets = {f"host-{i}": host for i, host in enumerate(hosts, 1)}
        self.targets["gateway"] = str(scope.gateway) if scope else "192.0.2.1"
        self.aliases = {host: alias for alias, host in self.targets.items()}
        with engine.begin() as db:
            row = db.execute(text("""
                SELECT i.state,e.type,e.evidence_refs AS opening,i.evidence_refs AS recovery
                FROM incidents i JOIN network_events e ON i.event_id=e.id WHERE i.id=:id
            """), {"id": claim.incident}).one()
            self.state = row.state
            self.kind = row.type if row.type in KINDS else "other"
            self.evidence: list[Record] = []
            opening = json.loads(row.opening)
            if row.type == "history_review":
                saved = Snapshot.model_validate(opening[0])
                if config.agent_provider not in ("ollama", "muse", "fake") or saved.destination != destination(config):
                    raise Denied("settings_changed")
                self.kind = "history_review"
                self.targets.clear()
                self.chat = {"question": saved.request.question, "days": saved.request.days,
                             "previous_turns": prior_turns(db, thread_key(config, saved.request.thread),
                                                          claim.incident)}
                self.evidence = [fact.model_dump() for fact in saved.facts]
                self.refs.update(fact.id for fact in saved.facts)
                opening = []
            if self.kind == "device_reachability" and opening:
                # Correlate the last opening check even when the job runs much later.
                anchor = opening[-1]
                try:
                    comparison = diagnose(db, config, anchor["device_id"], anchor["timestamp"],
                                          anchor["record_id"])
                except EvidenceUnavailable:  # Raw measurements may have expired.
                    pass
                else:
                    opening.extend(s.model_dump(mode="json", exclude_none=True)
                                   for s in comparison.evidence if s.source != "device_check")
            if self.kind == "device_review":
                self.targets = {}
                selected = datetime.fromisoformat(opening[0]["timestamp"])
            for phase, data in (("opening", opening), ("recovery", json.loads(row.recovery))):
                for i, raw in enumerate(data, 1):
                    sample = self.sample(raw)
                    if self.kind == "device_review" and sample.get("status") != "missing":
                        elapsed = selected - datetime.fromisoformat(raw["timestamp"])
                        sample["seconds_before"] = round(elapsed.total_seconds())
                    sample["id"] = f"{phase}-{i}"
                    self.refs.add(sample["id"])
                    self.evidence.append(sample)
            db.execute(text("UPDATE agent_runs SET context=:data WHERE id=:id"),
                       {"data": json.dumps(self.evidence), "id": claim.run})

    def sample(self, raw: Record) -> Record:
        # Construct a new record. Never forward names, MACs, DNS data, IPs or free text.
        target = raw.get("target", "")
        alias = self.aliases.setdefault(target, f"other-{len(self.aliases)}")
        protocol = raw.get("probe_type")
        item: Record = {"target": alias, "kind": protocol if protocol in KINDS else "observation"}
        if protocol == "service" and isinstance(raw.get("service_id"), int):
            service_alias = f"service-{raw['service_id']}"
            self.services[service_alias] = raw["service_id"]
            item["target"] = service_alias
            if raw.get("source") in ("website", "statuspage", "isdown", "rss", "atom"):
                item["source"] = raw["source"]
        if raw.get("source") == "address_change":
            item["kind"] = "address_change"
        if raw.get("source") == "incident" and raw.get("related_type") in KINDS:
            item["kind"] = "incident"
            item["incident_type"] = raw["related_type"]
        if raw.get("status") in {"ok", "error", "skipped", "observed", "stale", "completed",
                                  "unknown", "missing", "open", "recovered", "operational",
                                  "partial_outage", "major_outage", "maintenance", "reachable",
                                  "degraded", "failed"}:
            item["status"] = raw["status"]
        if raw.get("error_code"):
            item["error"] = safe_error(raw["error_code"])
        for field in ("latency_ms", "median_ms", "p95_ms", "threshold_ms", "sample_count",
                      "recurring_days"):
            if isinstance(raw.get(field), (float, int)):
                item[field] = round(raw[field], 2)
        if isinstance(raw.get("device_id"), int):
            item["device_id"] = raw["device_id"]
            self.devices.add(raw["device_id"])
        return item

    def context(self) -> Record:
        return {**self.chat, "incident_id": self.claim.incident, "kind": self.kind, "state": self.state,
                "evidence": self.evidence, "results": self.results,
                "active_targets": list(self.targets) if self.config.agent_active_probes else [],
                "calls_remaining": self.config.agent_max_calls - self.calls}

    def validate(self, decision: Decision) -> Record:
        tool = decision.tool
        if tool not in TOOLS:
            raise Denied("unknown_tool")
        if self.kind in ("device_review", "history_review") and tool != "record_findings":
            raise Denied("snapshot_only")
        if (tool == "record_findings") != (decision.findings is not None):
            raise Denied("invalid_arguments")
        if tool in ACTIVE:
            if not self.config.agent_active_probes or decision.target not in self.targets:
                raise Denied("target_denied")
            if tool == "resolve_dns" and decision.target == "gateway":
                raise Denied("target_denied")
        elif tool in SERVICE_TOOLS:
            if decision.target not in self.services:
                raise Denied("service_denied")
        elif decision.target is not None:
            raise Denied("invalid_arguments")
        if tool in DEVICE_TOOLS:
            if decision.device_id not in self.devices:
                raise Denied("device_denied")
        elif decision.device_id is not None:
            raise Denied("invalid_arguments")
        return decision.model_dump(exclude={"tool", "findings"}, exclude_none=True)

    def validate_findings(self, report: Findings) -> None:
        if report.incident_id != self.claim.incident:
            raise Denied("incident_mismatch")
        if report.status == "resolved" and self.state != "recovered":
            raise Denied("unsupported_resolution")
        for hypothesis in report.hypotheses:
            support = set(hypothesis.supporting)
            against = set(hypothesis.contradicting)
            if support & against or not (support | against) <= self.refs:
                raise Denied("invalid_evidence")

    def history(self, decision: Decision) -> list[Record]:
        now = time.time()
        with self.engine.connect() as db:
            if decision.tool in ("get_monitored_services", "get_device_services"):
                ids = db.scalars(text("""
                    SELECT id FROM services WHERE :device IS NULL OR id IN (
                        SELECT service_id FROM service_devices WHERE device_id=:device
                    ) ORDER BY id LIMIT 20
                """), {"device": decision.device_id})
                result_services = []
                for sid in ids:
                    alias = f"service-{sid}"
                    self.services[alias] = sid
                    result_services.append({"target": alias})
                return result_services
            if decision.tool in SERVICE_TOOLS:
                alias = decision.target or ""
                sid = self.services[alias]
                if decision.tool == "get_service_incidents":
                    return [{"target": alias, "status": r.state,
                             "minutes_ago": int((now-r.updated_at)/60)}
                            for r in db.execute(text("""
                                SELECT state,updated_at FROM incidents WHERE dedupe_key LIKE :key
                                AND state IN ('open','recovered') ORDER BY updated_at DESC LIMIT 10
                            """), {"key": f"service:{sid}:%"})]
                rows_service = db.execute(text("""
                    SELECT c.*,json_extract(s.config,'$.minutes') AS minutes FROM service_checks c
                    JOIN services s ON s.id=c.service_id WHERE c.service_id=:id
                    AND ((:latest AND c.id IN (SELECT max(id) FROM service_checks
                        WHERE service_id=:id GROUP BY source)) OR (NOT :latest AND checked>=:since))
                    ORDER BY checked DESC LIMIT 12
                """), {"id": sid, "since": now-86400,
                       "latest": decision.tool == "get_service_status"}).mappings()
                reports = []
                for reading in rows_service:
                    item = Reading.model_validate(reading)
                    age = now-reading["checked"]
                    stale = decision.tool == "get_service_status" and age > reading["minutes"]*120+60
                    reports.append({"target": alias, "source": item.source,
                                    "status": "stale" if stale else item.status,
                                    "minutes_ago": int(age/60)})
                return reports
            if decision.tool == "get_device_inventory":
                rows = db.execute(text("""
                    SELECT id,last_seen FROM devices ORDER BY last_seen DESC LIMIT 10
                """))
                result = []
                for row in rows:
                    self.devices.add(row.id)
                    result.append({"device_id": row.id, "minutes_ago": int((now-row.last_seen)/60)})
                return result
            if decision.tool == "get_device_history":
                return [{"device_id": decision.device_id, "minutes_ago": int((now-t)/60)}
                        for t in db.scalars(text("""
                            SELECT observed_at FROM device_observations
                            WHERE device_id=:device AND observed_at>=:since
                            ORDER BY observed_at DESC LIMIT 10
                        """), {"device": decision.device_id, "since": now-86400})]
            if decision.tool == "get_recent_events":
                return [{"kind": row.type if row.type in KINDS else "other",
                         "minutes_ago": int((now-row.timestamp)/60)}
                        for row in db.execute(text("""
                            SELECT type,timestamp FROM network_events WHERE timestamp>=:since
                              AND type NOT IN ('history_review','adapter_sample')
                            ORDER BY timestamp DESC LIMIT 10
                        """), {"since": now-86400})]
            if decision.tool == "get_network_baseline":
                query = """SELECT metric AS probe_type,target,median AS median_ms,
                           p95 AS p95_ms,sample_count FROM baselines ORDER BY updated_at DESC LIMIT 10"""
            elif decision.tool == "get_probe_history":
                query = """SELECT probe_type,target,status,latency_ms,error_code FROM probe_results
                           WHERE timestamp>=:since ORDER BY timestamp DESC,id DESC LIMIT 12"""
            else:
                raise Denied("unknown_tool")
            return [self.sample(dict(row)) for row in
                    db.execute(text(query), {"since": now-3600}).mappings()]

    async def diagnostic(self, decision: Decision) -> list[Record]:
        alias = decision.target
        if alias is None or alias not in self.targets:
            raise Denied("target_denied")
        scope = self.config.live
        if not scope:
            # Fixture diagnostics never open sockets.
            return [{"target": alias, "status": "ok", "simulated": True}]
        collector = LiveCollector(scope, self.config.timeout_seconds)
        host = self.targets[alias]
        if alias == "gateway":
            probes = await collector.collect("gateway")
        elif decision.tool == "resolve_dns":
            source = linux.source_address(scope)

            async def lookup() -> None:
                await resolve(scope, host, source, self.config.timeout_seconds)

            probes = [await collector.measure("dns", host, lookup)]
        else:
            probes = [*await collector.external(host, linux.source_address(scope))]
        return [self.sample(vars(p)) for p in probes]

    async def dispatch(self, decision: Decision) -> Findings | None:
        if self.calls >= self.config.agent_max_calls:
            raise Denied("tool_limit")
        self.calls += 1
        started = time.monotonic()
        tool = decision.tool if decision.tool in TOOLS else "unknown"
        error = None
        try:
            args = self.validate(decision)
        except Denied as exc:
            error = str(exc)
            args = {}
        with self.engine.begin() as db:
            if not error and tool in ACTIVE and db.scalar(text("""
                SELECT 1 FROM tool_executions WHERE tool IN ('test_connectivity','resolve_dns')
                AND arguments=:args AND decision='allowed' AND started_at>:since LIMIT 1
            """), {"args": json.dumps(args), "since": time.time()-60}):
                error = "probe_cooldown"
            audit = db.execute(text("""
                INSERT INTO tool_executions(run_id,tool,arguments,decision,started_at,error_code)
                VALUES (:run,:tool,:args,:decision,:now,:error) RETURNING id
            """), {"run": self.claim.run, "tool": tool, "args": json.dumps(args),
                   "decision": "denied" if error else "allowed", "now": time.time(),
                   "error": error}).scalar_one()
        rows: list[Record] = []
        try:
            if error:
                raise Denied(error)
            if decision.findings:
                self.validate_findings(decision.findings)
                return decision.findings
            rows = await self.diagnostic(decision) if tool in ACTIVE else self.history(decision)
            for i, item in enumerate(rows, 1):
                item["id"] = f"tool-{audit}-{i}"
                self.refs.add(item["id"])
            self.results.append({"tool": tool, "records": rows})
            return None
        except Denied as exc:
            error = str(exc)
            raise
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except Exception:
            error = "tool_error"
            raise
        finally:
            with self.engine.begin() as db:
                db.execute(text("""
                    UPDATE tool_executions SET duration_ms=:ms,result=:rows,error_code=:error,
                        decision=:decision WHERE id=:id
                """), {"id": audit, "ms": int((time.monotonic()-started)*1000),
                       "rows": json.dumps(rows), "error": error,
                       "decision": "denied" if error and error not in ("cancelled", "tool_error")
                       else "allowed"})
