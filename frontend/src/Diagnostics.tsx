import { Evidence, type Sample } from "./Evidence.tsx";
import { useEffect, useState } from "react";
import { Investigations } from "./Investigations.tsx";
import { read, stamp, type Device } from "./data.ts";

type Check = { id: number; checked_at: string; status: string };
type Report = {
  check_id?: number;
  compared_at: string;
  confidence: string;
  summary: string;
  next_steps: string[];
  limitations: string[];
  evidence: Sample[];
};

function Comparison({ device, check }: { device: Device; check?: Check }) {
  const [result, show] = useState<Report>();
  const [failed, fail] = useState(false);
  const [reload, refresh] = useState(0);
  const path = "devices/" + device.id + "/diagnostics" + (check ? "?check_id=" + check.id : "");
  useEffect(() => {
    let active = true;
    read<Report>(path).then(report => {
      if (active) { show(report); fail(false); }
    }).catch(() => { if (active) fail(true); });
    return () => { active = false; };
  }, [path, reload]);
  if (failed) return <p role="alert">Comparison unavailable. The reading may have expired.{" "}
    <button onClick={() => refresh(n => n + 1)}>Retry</button></p>;
  if (!result) return <p role="status">Comparing recorded checks…</p>;
  const samples = (source: string) => result.evidence.filter(s => s.source === source);
  const checks = samples("device_check");
  const peers = samples("peer");
  const changes = samples("address_change");
  const incidents = samples("incident");
  return (
    <div className="comparison">
      <div className="row">
        <small>Local report · {stamp(result.compared_at)} · {result.confidence} confidence</small>
        {!check && <button onClick={() => { show(undefined); refresh(n => n + 1); }}>Refresh report</button>}
      </div>
      <h3>{result.summary}</h3>
      {checks.length > 0 && <p>
        <strong>Selected check · {checks[0].status === "ok" ? "Replied" :
          checks[0].status === "error" ? "No reply" : "Inconclusive"}</strong>{" "}
        {checks.filter(s => s.status === "ok").length} of {checks.length} recent device checks received replies.
        {peers.length > 0 && <> {peers.filter(s => s.status === "ok").length} of {peers.length} other monitored devices replied in the same round.</>}
      </p>}
      <h4>What to check next</h4>
      <Evidence title="Linked services at this time" samples={samples("service")} />
      <ol>{result.next_steps.map(step => <li key={step}>{step}</li>)}</ol>
      {result.limitations.map(note => <small key={note}>{note}</small>)}
      <details open>
        <summary>Network checks from the Pi</summary>
        <Evidence samples={samples("probe")} />
      </details>
      {checks.length > 0 && <details>
        <summary>Device and peer replies</summary>
        <Evidence samples={[...checks, ...peers]} />
      </details>}
      <details>
        <summary>Address changes in 24 hours ({changes.length}) · Overlapping incidents ({incidents.length})</summary>
        <small>Shows up to three address changes in the preceding day and eight incidents overlapping the preceding hour. Times show when incidents opened.</small>
        <Evidence samples={[...changes, ...incidents]} />
      </details>
      <Investigations device={device} checkId={result.check_id} />
    </div>
  );
}

export function Diagnostics({ device, checks }: { device: Device; checks: Check[] }) {
  const [open, toggle] = useState(false);
  const [check, select] = useState<Check>();
  const options = check && !checks.some(c => c.id === check.id) ? [check, ...checks] : checks;
  return (
    <div className="diagnostics">
      <div className="row">
        <button aria-expanded={open} onClick={() => toggle(!open)}>
          {open ? "Close investigation" : "Investigate device"}
        </button>
        {open && options.length > 0 ?
          <label>Compare at{" "}
            <select value={check?.id ?? ""} onChange={e => select(options.find(c => c.id === Number(e.target.value)))}>
              <option value="">Latest check</option>
              {options.map(c => <option key={c.id} value={c.id}>{stamp(c.checked_at)} · {c.status}</option>)}
            </select>
          </label> : <small>Uses saved measurements. No new probes or model calls.</small>}
      </div>
      {open && <Comparison key={check?.id ?? "latest"} device={device} check={check} />}
    </div>
  );
}
