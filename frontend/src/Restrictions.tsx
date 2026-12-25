import { evidenceStatus, stamp, type Overview } from "./data.ts";

const labels: Record<string, string> = {
  router_udp: "Router · UDP", router_tcp: "Router · TCP",
  public_udp: "Public · UDP", public_tcp: "Public · TCP", direct_https: "Direct HTTPS",
};

export function Restrictions({ data }: { data: Overview }) {
  const report = data.restriction;
  if (!report) return null;
  const collector = data.collectors.find(c => c.job === "restriction");
  const stale = collector?.status !== "waiting" && (!collector || collector.stale || collector.status === "error");
  const { checks, signal } = report;
  const first = checks[0];
  return <section className="restrictions">
    <div className="row">
      <h2>Network restrictions</h2>
      {first && <small>{first.vantage} · {stamp(first.timestamp)}</small>}
    </div>
    <p role="status">{stale ? "Comparison unavailable or delayed. Check collector health." : report.summary}</p>
    {first && <>
      <small>{stale && "Last recorded results · "}DNS for {first.target} · HTTPS by verified name at a fixed IP</small>
      <ul>{checks.map(check => <li key={check.probe_type}>
        <strong>{labels[check.probe_type]}</strong>
        <small>{check.resolver ?? check.target}</small>
        <span className={"signal " + (stale ? "uncertain" : check.status === "ok" ? "ok" : "issue")}>
          {evidenceStatus({ ...check, error_code: check.error_code ?? undefined,
            latency_ms: check.latency_ms ?? undefined })}
        </span>
      </li>)}</ul>
      {signal && !stale && <p>Review parental controls, access schedules and firewall rules.
        Compare another device. Three matching rounds open an incident.</p>}
      <small>These checks reflect the Pi’s connection. A refusal or timeout alone cannot identify who caused it.</small>
    </>}
  </section>;
}
