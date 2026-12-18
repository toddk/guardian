import json
import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Engine, text

State = Literal["open", "recovered", "observed"]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


class Incident(BaseModel):
    id: int
    event_id: int
    type: str
    severity: str
    state: State
    opened_at: datetime
    updated_at: datetime
    summary: str
    confidence: str
    recommended_action: str


class Evidence(BaseModel):
    source: str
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


class IncidentDetail(Incident):
    evidence: list[Evidence]
    recovery: list[Evidence]


class Hourly(BaseModel):
    hour: datetime
    probe_type: str
    target: str
    vantage: str
    resolver: str | None
    samples: int
    errors: int
    skipped: int
    mean_ms: float | None
    max_ms: float | None


FIELDS = """
    i.id,i.event_id,e.type,e.severity,i.state,i.opened_at,i.updated_at,
    i.summary,i.confidence,i.recommended_action
"""


def register_history(app: FastAPI, store: Engine) -> None:
    @app.get("/api/v1/incidents")
    def incidents(state: State | None = None, limit: Limit = 50, offset: Offset = 0) -> list[Incident]:
        with store.connect() as db:
            rows = db.execute(text(f"""
                SELECT {FIELDS} FROM incidents i JOIN network_events e ON e.id=i.event_id
                WHERE (:state IS NULL OR i.state=:state)
                ORDER BY (i.state='open') DESC, i.updated_at DESC, i.id DESC
                LIMIT :limit OFFSET :offset
            """), {"state": state, "limit": limit, "offset": offset}).mappings()
            return [Incident.model_validate(row) for row in rows]

    @app.get("/api/v1/incidents/{incident_id}", response_model_exclude_none=True)
    def detail(incident_id: int) -> IncidentDetail:
        if not 0 < incident_id < 2**63:
            raise HTTPException(404, "incident_not_found")
        with store.connect() as db:
            row = db.execute(text(f"""
                SELECT {FIELDS}, e.evidence_refs AS opening, i.evidence_refs AS closing
                FROM incidents i JOIN network_events e ON e.id=i.event_id WHERE i.id=:id
            """), {"id": incident_id}).mappings().first()
            if row is None:
                raise HTTPException(404, "incident_not_found")
            return IncidentDetail.model_validate({
                **row, "evidence": json.loads(row["opening"]), "recovery": json.loads(row["closing"]),
            })

    @app.get("/api/v1/metrics/hourly")
    def hourly(days: Annotated[int, Query(ge=1, le=3650)] = 7,
               probe_type: Literal["gateway", "dns", "https"] | None = None,
               target: Annotated[str | None, Query(max_length=253)] = None,
               limit: Limit = 200, offset: Offset = 0) -> list[Hourly]:
        with store.connect() as db:
            rows = db.execute(text("""
                SELECT hour,probe_type,target,vantage,nullif(resolver,'') AS resolver,
                       samples,errors,skipped,latency_sum/nullif(latency_count,0) AS mean_ms,max_ms
                FROM hourly_metrics WHERE hour+3600>:since
                AND (:kind IS NULL OR probe_type=:kind) AND (:target IS NULL OR target=:target)
                ORDER BY hour DESC,probe_type,target,vantage,resolver LIMIT :limit OFFSET :offset
            """), {"since": time.time()-86400*days, "kind": probe_type, "target": target,
                   "limit": limit, "offset": offset}).mappings()
            return [Hourly.model_validate(row) for row in rows]
