"""Local-only, immutable history reviews on the existing investigation queue."""
import hashlib
import json
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, text

from guardian.config import Settings
from guardian.health import history


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    thread: UUID
    days: Literal[1, 7, 30]
    question: str = Field(min_length=3, max_length=400)

    @field_validator("question")
    @classmethod
    def printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Use one line of text")
        return value


class Fact(BaseModel):
    id: str
    kind: Literal["gateway", "dns", "https", "incidents"]
    detail: str = Field(max_length=500)


class Snapshot(BaseModel):
    request: Question
    destination: str
    facts: list[Fact] = Field(min_length=1, max_length=12)


def destination(config: Settings) -> str:
    identity = [config.agent_provider, config.ollama_host, config.ollama_model,
                config.muse_host, config.muse_model]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def thread_key(config: Settings, thread: UUID) -> str:
    return f"history_review:{destination(config)}:{thread}"


def snapshot(db: Connection, config: Settings, question: Question, now: float) -> Snapshot:
    report = history(db, question.days, now)
    facts: list[Fact] = []
    total = report.total

    def when(dt: datetime) -> str:
        return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")

    def add(kind: Literal["gateway", "dns", "https", "incidents"], detail: str) -> None:
        facts.append(Fact(id=f"opening-{len(facts)+1}", kind=kind, detail=detail))

    for kind in ("gateway", "dns", "https"):
        c = total.checks[kind]
        times = f" Mean {c.mean_ms} ms, peak {c.max_ms} ms." if c.mean_ms is not None else ""
        result = f"Failed {c.errors} of {c.attempts} attempts" if c.attempts else "No attempts recorded"
        add(kind, f"{result}, {c.skipped} skipped. "
            f"Samples in {c.hours} of {24*question.days} hours.{times}")
        measured = [p for p in report.buckets if p.checks[kind].attempts]
        if measured:
            worst = max(measured, key=lambda p: p.checks[kind].errors)
            if worst.checks[kind].errors:
                add(kind, f"Most failures from {when(worst.start)} to {when(worst.end)}. "
                    f"{worst.checks[kind].errors} failed of {worst.checks[kind].attempts} attempts.")
            timed = [p for p in measured if p.checks[kind].mean_ms is not None]
            if timed:
                slow = max(timed, key=lambda p: p.checks[kind].mean_ms or 0)
                add(kind, f"Highest period mean {slow.checks[kind].mean_ms} ms from "
                    f"{when(slow.start)} to {when(slow.end)}.")
    types = ("dns", "gateway", "external", "service", "latency", "stale_collector",
             "device_reachability", "restriction")
    breakdown = ", ".join(f"{k} {total.incidents[k]}" for k in types if k in total.incidents)
    add("incidents", f"{when(total.start)} to {when(total.end)}. "
        f"{sum(total.incidents.values())} retained warning openings. {breakdown}")
    return Snapshot(request=question, destination=destination(config), facts=facts)


def prior_turns(db: Connection, key: str, incident: int) -> list[dict[str, str]]:
    rows = db.execute(text("""
        SELECT json_extract(e.evidence_refs,'$[0].request.question') AS question,
               json_extract(r.outcome,'$.summary') AS answer
        FROM incidents i JOIN network_events e ON e.id=i.event_id
        JOIN jobs j ON j.incident_id=i.id JOIN agent_runs r ON r.job_id=j.id
        WHERE i.dedupe_key=:key AND i.id<:id AND r.status='completed'
        ORDER BY i.id DESC LIMIT 2
    """), {"key": key, "id": incident}).all()
    return [{"question": row.question[:400], "answer": row.answer[:500]} for row in reversed(rows)]
