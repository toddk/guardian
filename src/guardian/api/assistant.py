import json
import time
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Engine, text

from guardian.agent.queue import enqueue
from guardian.agent.schema import Findings
from guardian.api.auth import same_origin, signed_in
from guardian.assistant import Fact, Question, Snapshot, destination, snapshot, thread_key
from guardian.config import Settings
from guardian.engine import Rule, record
from guardian.preferences import effective


class Turn(BaseModel):
    job: int
    question: str
    days: int
    facts: list[Fact]
    status: str
    error: str | None
    answer: Findings | None


class Chat(BaseModel):
    provider: str
    destination: str
    turns: list[Turn]


def register_assistant(app: FastAPI, store: Engine, base: Settings) -> None:
    @app.get("/api/v1/assistant")
    def conversation(thread: UUID) -> Chat:
        config = effective(store, base)
        turns = []
        with store.connect() as db:
            rows = db.execute(text("""
                SELECT j.id,j.status,e.evidence_refs,r.error_code,r.outcome
                FROM incidents i JOIN network_events e ON e.id=i.event_id
                JOIN jobs j ON j.incident_id=i.id
                LEFT JOIN agent_runs r ON r.id=(SELECT max(id) FROM agent_runs WHERE job_id=j.id)
                WHERE i.dedupe_key=:key ORDER BY j.id DESC LIMIT 12
            """), {"key": thread_key(config, thread)})
            for row in rows:
                saved = Snapshot.model_validate(json.loads(row.evidence_refs)[0])
                turns.append(Turn(job=row.id, question=saved.request.question,
                                  days=saved.request.days, facts=saved.facts, status=row.status,
                                  error=row.error_code, answer=Findings.model_validate_json(row.outcome)
                                  if row.status == "completed" and row.outcome else None))
        return Chat(provider=config.agent_provider, destination=destination(config), turns=turns[::-1])

    @app.post("/api/v1/assistant/clear", status_code=204)
    def clear(request: Request, thread: UUID) -> None:
        same_origin(request)
        if not signed_in(request):
            raise HTTPException(401, "login_required")
        key = thread_key(effective(store, base), thread)
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if db.scalar(text("""
                SELECT 1 FROM jobs j JOIN incidents i ON i.id=j.incident_id
                WHERE i.dedupe_key=:key AND j.status IN ('queued','running','deferred')
            """), {"key": key}):
                raise HTTPException(409, "investigation_active")
            db.execute(text("""
                DELETE FROM network_events WHERE type='history_review' AND dedupe_key=:key
            """), {"key": key})

    @app.post("/api/v1/assistant", status_code=202)
    def ask(request: Request, question: Question,
            idempotency_key: Annotated[UUID, Header()],
            if_match: Annotated[str, Header()]) -> dict[str, int]:
        same_origin(request)
        if not signed_in(request):
            raise HTTPException(401, "login_required")
        config = effective(store, base)
        if config.agent_provider not in ("ollama", "muse", "fake"):
            raise HTTPException(403, "local_provider_required")
        if if_match != destination(config):
            raise HTTPException(409, "settings_changed")
        key = thread_key(config, question.thread)
        now = time.time()
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            previous = db.execute(text("""
                SELECT j.id,e.evidence_refs FROM jobs j JOIN incidents i ON i.id=j.incident_id
                JOIN network_events e ON e.id=i.event_id
                WHERE i.dedupe_key=:key AND j.idempotency_key=i.id||':'||:request
            """), {"key": key, "request": str(idempotency_key)}).first()
            if previous:
                if Snapshot.model_validate(json.loads(previous.evidence_refs)[0]).request != question:
                    raise HTTPException(409, "idempotency_key_reused")
                return {"job": previous.id}
            if db.scalar(text("""
                SELECT 1 FROM jobs j JOIN incidents i ON i.id=j.incident_id
                WHERE i.dedupe_key LIKE 'history_review:%'
                AND j.status IN ('queued','running','deferred') LIMIT 1
            """)):
                raise HTTPException(409, "investigation_active")
            if db.scalar(text("""
                SELECT count(*) FROM jobs j JOIN incidents i ON i.id=j.incident_id
                WHERE i.dedupe_key LIKE 'history_review:%' AND j.created_at>:since
            """), {"since": now-60}) >= 6:
                raise HTTPException(429, "investigation_cooldown")
            saved = snapshot(db, config, question, now)
            rule = Rule("history_review", key.split(":", 1)[1], "Network history question",
                        "Review the evidence in Ask Guardian.")
            incident = record(db, rule, now, [saved.model_dump(mode="json")], observed=True)
            return {"job": enqueue(db, incident, config.agent_provider, now, str(idempotency_key))}
