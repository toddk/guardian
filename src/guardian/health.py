"""Read-only summaries of retained hourly measurements and incident openings."""
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import Connection, text

PERIODS = (1, 7, 30)
PROTOCOLS = ("gateway", "dns", "https")


class Checks(BaseModel):
    attempts: int = 0
    errors: int = 0
    skipped: int = 0
    mean_ms: float | None = None
    max_ms: float | None = None
    hours: int = 0


class Period(BaseModel):
    start: datetime
    end: datetime
    checks: dict[str, Checks] = Field(default_factory=lambda: {k: Checks() for k in PROTOCOLS})
    incidents: dict[str, int] = Field(default_factory=dict)


class History(BaseModel):
    total: Period
    buckets: list[Period]


def history(db: Connection, days: int, now: float) -> History:
    """Include the current partial hour. Keep empty intervals explicit."""
    if days not in PERIODS:
        raise ValueError("unsupported history window")
    width = 3600 if days == 1 else 86400
    start = (int(now)//3600 + 1 - 24*days)*3600

    def period(begin: int, end: float) -> Period:
        return Period.model_validate({"start": begin, "end": end})

    buckets = [period(t, min(t+width, now)) for t in range(start, start+days*86400, width)]
    total = period(start, now)
    params = {"start": start, "now": now, "width": width}
    # Compute totals from counts and sums, never averages of hourly averages.
    for row in db.execute(text("""
        WITH samples AS (
          SELECT hour, probe_type, samples, errors, skipped, latency_sum, latency_count,
                 max_ms, (hour-:start)/:width AS bucket FROM hourly_metrics
          WHERE hour BETWEEN :start AND :now AND probe_type IN ('gateway','dns','https')
        ), grouped AS (
          SELECT * FROM samples UNION ALL
          SELECT hour, probe_type, samples, errors, skipped,
                 latency_sum, latency_count, max_ms, -1 FROM samples
        )
        SELECT bucket, probe_type, sum(samples-skipped) AS attempts, sum(errors) AS errors,
               sum(skipped) AS skipped, count(DISTINCT hour) AS hours,
               round(sum(latency_sum)/nullif(sum(latency_count),0), 2) AS mean_ms,
               max(max_ms) AS max_ms
        FROM grouped GROUP BY bucket, probe_type
    """), params).mappings():
        dest = total if row["bucket"] == -1 else buckets[row["bucket"]]
        dest.checks[row["probe_type"]] = Checks.model_validate(row)
    for index, kind, count in db.execute(text("""
        SELECT cast((e.timestamp-:start)/:width AS INTEGER), e.type, count(*)
        FROM network_events e JOIN incidents i ON i.event_id=e.id
        WHERE e.timestamp BETWEEN :start AND :now AND e.severity='warning'
        GROUP BY 1,2
    """), params):
        buckets[index].incidents[kind] = count
        total.incidents[kind] = total.incidents.get(kind, 0) + count
    return History(total=total, buckets=buckets)
