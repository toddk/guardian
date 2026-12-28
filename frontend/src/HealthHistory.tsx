import { useEffect, useState } from "react";
import { Modal } from "./Modal.tsx";
import { read, stamp } from "./data.ts";

type Checks = {
  attempts: number; errors: number; skipped: number; mean_ms: number | null;
  max_ms: number | null; hours: number;
};
type Period = {
  start: string; end: string; checks: Record<string, Checks>; incidents: Record<string, number>;
};
type History = { total: Period; buckets: Period[] };
const names: Record<string, string> = { gateway: "Gateway", dns: "DNS", https: "HTTPS" };
const incidents = (period: Period) => Object.values(period.incidents).reduce((a, b) => a+b, 0);
const success = (checks: Checks) => checks.attempts ? 100*(checks.attempts-checks.errors)/checks.attempts : null;
const ms = (value: number | null) => value == null ? "—" : value.toFixed(1) + " ms";
const range = (p: Period) => stamp(p.start) + " – " + stamp(p.end);
const percent = (value: number | null) => value == null ? "No attempts" : value.toFixed(2) + "%";
const kinds = ["Success", "Mean latency", "Incidents"];

function Trends({ history, days }: { history: History; days: number }) {
  const { total, buckets } = history;
  const [protocol, select] = useState("https");
  const [metric, change] = useState(kinds[0]);
  const [index, inspect] = useState(buckets.length-1);
  const period = buckets[index];
  const check = period.checks[protocol];
  const counts = metric === "Incidents";
  const times = metric === "Mean latency";
  const values = buckets.map(p => counts ? incidents(p) : times ? p.checks[protocol].mean_ms : success(p.checks[protocol]));
  const label = (n: number | null) => counts ? n + " openings" : times ? ms(n) : percent(n);
  const peak = counts || times ? Math.max(1, ...values.map(n => n ?? 0)) : 100;
  return <>
    <small>{range(total)} · Current hour is partial</small>
    <div className="health-cards">
      {Object.entries(names).map(([key, name]) => {
        const c = total.checks[key];
        return <button key={key} aria-pressed={!counts && key === protocol}
          onClick={() => { select(key); if (counts) change(kinds[0]); }}>
          {name} success<strong>{percent(success(c))}</strong>
          <small>{c.attempts-c.errors} of {c.attempts} attempts · {c.skipped} skipped</small>
          <small>{ms(c.mean_ms)} mean · {c.hours} of {days*24} hours sampled</small>
        </button>;
      })}
      <button aria-pressed={counts} onClick={() => change("Incidents")}>
        Incidents opened<strong>{incidents(total)}</strong>
        <small>All warning types</small>
      </button>
    </div>
    <div className="row">
      <h3>{counts ? "Incident openings" : names[protocol]} by {days === 1 ? "hour" : "24-hour period"}</h3>
      <div className="row">{kinds.map(k => <button key={k} aria-pressed={metric === k}
        onClick={() => change(k)}>{k}</button>)}</div>
    </div>
    <small>Scale 0 – {label(peak)} · Select a bar to inspect it. Stripes indicate missing measurements.</small>
    <div className="health-chart">
      {values.map((value, i) => <button key={i} aria-pressed={index === i}
        aria-label={range(buckets[i]) + " · " + label(value)} title={range(buckets[i]) + " · " + label(value)}
        onClick={() => inspect(i)} onFocus={() => inspect(i)}>
        {value != null && <span style={{height: Math.max(2, value/peak*100) + "%"}} />}
      </button>)}
    </div>
    <div className="row">
      <button disabled={!index} onClick={() => inspect(index-1)}>Earlier</button>
      <small aria-live="polite">{range(period)} · {label(values[index])}</small>
      <button disabled={index === buckets.length-1} onClick={() => inspect(index+1)}>Later</button>
    </div>
    {counts ? <p>{Object.entries(period.incidents).map(([kind,n]) => kind.replaceAll("_"," ") + " " + n)
      .join(" · ") || "No incident openings recorded."}</p> :
      <p>{check.attempts} attempted · {check.errors} failed · {check.skipped} skipped · {ms(check.mean_ms)} mean · {ms(check.max_ms)} peak</p>}
    <small>Success measures recorded attempts across all retained targets. Skipped checks and gaps do not count as outages.
      Incident counts depend on retention. Latency measures response time. Bandwidth is unmeasured.</small>
  </>;
}

export function HealthHistory({ close }: { close: () => void }) {
  const [days, setDays] = useState(7);
  const [history, setHistory] = useState<History>();
  const [failed, fail] = useState(false);
  const [revision, refresh] = useState(0);
  useEffect(() => {
    let active = true;
    read<History>("health-history?days=" + days)
      .then(value => { if (active) setHistory(value); })
      .catch(() => { if (active) fail(true); });
    return () => { active = false; };
  }, [days, revision]);
  return <Modal title="Health history" close={close} className="health-history">
    <div className="row">
      <div className="row">{[1,7,30].map(n => <button key={n} aria-pressed={days === n}
        onClick={() => { if (n !== days) { setHistory(undefined); fail(false); setDays(n); } }}>
        {n === 1 ? "24 hours" : n + " days"}</button>)}</div>
      <button onClick={() => { setHistory(undefined); fail(false); refresh(n => n+1); }}>Refresh</button>
    </div>
    {failed ? <p role="alert">Could not load history. Refresh to retry.</p> :
      history ? <Trends history={history} days={days} /> : <p role="status">Loading history…</p>}
  </Modal>;
}
