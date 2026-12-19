import { useEffect, useState } from "react";
import { Investigations } from "./Investigations.tsx";
import { read, stamp, type Overview } from "./data.ts";

type Incident = {
  id: number;
  state: "open" | "observed" | "recovered";
  opened_at: string;
  updated_at: string;
  confidence: string;
  summary: string;
  recommended_action: string;
};

type Sample = {
  timestamp: string;
  source: string;
  target: string;
  status: string;
  probe_type?: string;
  error_code?: string;
  latency_ms?: number;
  vantage?: string;
  resolver?: string;
  mac?: string;
  record_id?: number;
  median_ms?: number;
  p95_ms?: number;
  threshold_ms?: number;
  last_completed?: string;
};

type Detail = Incident & { evidence: Sample[]; recovery: Sample[] };

const size = 5;

function Evidence({ title, samples }: { title: string; samples: Sample[] }) {
  if (!samples.length) return null;
  return (
    <>
      <h3>{title}</h3>
      <ul className="evidence">
        {samples.map((s, index) => (
          <li key={index}>
            <time dateTime={s.timestamp}>{stamp(s.timestamp)}</time>
            <span>
              {(s.probe_type || s.source).toUpperCase()} · {s.target}
              {s.vantage && " via " + s.vantage}
              {s.resolver && " · DNS " + s.resolver}
              {s.mac && " · " + s.mac}
              {s.record_id && <small>Record #{s.record_id}</small>}
              {s.last_completed && <small>Last completed {stamp(s.last_completed)}</small>}
              {s.threshold_ms != null && (
                <small>
                  Median {s.median_ms} ms · P95 {s.p95_ms} ms · threshold {s.threshold_ms} ms
                </small>
              )}
            </span>
            <strong className={s.status}>
              {s.error_code ?? (s.latency_ms == null ? s.status : s.latency_ms + " ms")}
            </strong>
          </li>
        ))}
      </ul>
    </>
  );
}

function IncidentDetails({ incident }: { incident: Detail }) {
  return (
    <div className="incident-detail">
      <small>
        #{incident.id} · {stamp(incident.opened_at)} · {incident.confidence} confidence
      </small>
      <p>{incident.recommended_action}</p>
      <Evidence title="Supporting evidence" samples={incident.evidence} />
      <Evidence title="Recovery checks" samples={incident.recovery} />
      <Investigations key={incident.id} incident={incident} />
    </div>
  );
}

export function Incidents({ data }: { data: Overview }) {
  const [page, setPage] = useState(0);
  const [filter, setFilter] = useState("");
  const [selected, select] = useState<number>();
  const [rows, setRows] = useState<Incident[]>();
  const [detail, setDetail] = useState<Detail>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    async function refresh() {
      const query = new URLSearchParams({limit: String(size + 1), offset: String(page * size)});
      if (filter) query.set("state", filter);
      try {
        const list = await read<Incident[]>("incidents?" + query);
        if (!active) return;
        setRows(list);
        if (selected && list.slice(0, size).some(item => item.id === selected)) {
          const result = await read<Detail>("incidents/" + selected);
          if (active) setDetail(result);
        } else if (selected) {
          select(undefined);
        }
        if (active) setFailed(false);
      } catch {
        if (active) setFailed(true);
      }
    }
    refresh();
    return () => { active = false; };
  }, [data, filter, page, selected]);

  function goTo(index: number) {
    select(undefined);
    setRows(undefined);
    setPage(index);
  }

  return (
    <section className="incidents">
      <div className="row">
        <h2>Incidents <em>{data.open_incidents} open</em></h2>
        <select aria-label="Filter incidents" value={filter} onChange={event => {
          setFilter(event.target.value);
          goTo(0);
        }}>
          <option value="">All activity ({data.incident_count})</option>
          <option value="open">Open</option>
          <option value="recovered">Recovered</option>
          <option value="observed">Observations</option>
        </select>
      </div>
      {failed && <p role="alert">Could not refresh incidents. Retrying…</p>}
      {!rows && !failed && <p>Loading incidents…</p>}
      {rows?.length === 0 && <p>No matching activity.</p>}
      {rows?.slice(0, size).map(item => (
        <article key={item.id}>
          <button className="incident-toggle" aria-expanded={selected === item.id}
            onClick={() => {
              setDetail(undefined);
              select(selected === item.id ? undefined : item.id);
            }}>
            <span className={"badge " + item.state}>{item.state}</span>
            <strong>{item.summary}</strong>
            <small>{stamp(item.updated_at)}</small>
            <span aria-hidden="true">{selected === item.id ? "−" : "+"}</span>
          </button>
          {selected === item.id && (
            detail?.id === item.id ? <IncidentDetails incident={detail} /> :
            !failed && <p>Loading evidence…</p>
          )}
        </article>
      ))}
      {(page > 0 || (rows && rows.length > size)) && (
        <div className="row pager">
          <button disabled={page === 0} onClick={() => goTo(page-1)}>Previous</button>
          <small>Page {page+1}</small>
          <button disabled={!rows || rows.length <= size} onClick={() => goTo(page+1)}>Next</button>
        </div>
      )}
    </section>
  );
}
