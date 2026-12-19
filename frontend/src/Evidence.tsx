import { evidenceStatus, stamp } from "./data.ts";

export type Sample = {
  timestamp: string;
  source: string;
  target: string;
  previous_ip?: string;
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

export function Evidence({ title, samples }: { title?: string; samples: Sample[] }) {
  if (!samples.length) return null;
  return (
    <>
      {title && <h3>{title}</h3>}
      <ul className="evidence">
        {samples.map((s, index) => (
          <li key={index}>
            {s.status === "missing" ? <span>No recent sample</span> :
              <time dateTime={s.timestamp}>{stamp(s.timestamp)}</time>}
            <span>
              {s.source !== "peer" && (s.probe_type || s.source).replaceAll("_", " ").toUpperCase() + " · "}
              {s.previous_ip && s.previous_ip + " → "}
              {s.source === "incident" ? s.target.replaceAll("_", " ") : s.target}
              {s.vantage && " via " + s.vantage}
              {s.resolver && " · DNS " + s.resolver}
              {s.mac && " · " + s.mac}
              {s.record_id && (title || s.source === "incident") &&
                <small>{s.source === "incident" ? "Incident" : "Record"} #{s.record_id}</small>}
              {s.last_completed && <small>Last completed {stamp(s.last_completed)}</small>}
              {s.threshold_ms != null && (
                <small>
                  Median {s.median_ms} ms · P95 {s.p95_ms} ms · threshold {s.threshold_ms} ms
                </small>
              )}
            </span>
            <strong className={s.status}>
              {evidenceStatus(s)}
            </strong>
          </li>
        ))}
      </ul>
    </>
  );
}
