import { stamp, type Overview } from "./data.ts";

export type Integration = {
  key: string;
  title: string;
  description: string;
  interval: number;
  counters: { key: string; label: string }[];
};

const states = {
  waiting: "Waiting for the worker",
  ready: "Receiving readings",
  stale: "Reading delayed",
  unavailable: "Source unavailable",
  timeout: "Read timed out",
  invalid_data: "Unexpected data",
};

function Readings({ adapter, status }: {
  adapter: Integration; status: Overview["integrations"][number];
}) {
  return <>
    {status.attempted && status.state !== "ready" && <small>Last attempt {stamp(status.attempted)}</small>}
    {status.state === "waiting" && <p>The first reading will appear here automatically.</p>}
    {status.state === "stale" && <p>Check the Guardian worker. These readings may be out of date.</p>}
    {["unavailable", "timeout", "invalid_data"].includes(status.state) &&
      <p role="status">Guardian will retry automatically. Check whether the worker can read the source.</p>}
    {status.completed && <>
      <small>Last successful reading {stamp(status.completed)}</small>
      <dl className="integration-counters">
        {adapter.counters.map(field => <div key={field.key}>
          <dt>{field.label}</dt>
          <dd>{status.values[field.key]?.toLocaleString() ?? "—"}</dd>
          {status.interval != null && <small>+{status.changes[field.key]?.toLocaleString()} in {status.interval}s</small>}
        </div>)}
      </dl>
      <small>Totals since the source last reset. Changes require two recent readings without a counter reset.</small>
    </>}
  </>;
}

export function Integrations({ catalog, data, enabled, source }: {
  catalog: Integration[]; data: Overview; enabled: string[]; source: string | null;
}) {
  return <>
    <p>Choose which read-only sources Guardian can use. Readings stay on this appliance and are excluded from model prompts.</p>
    {catalog.map(adapter => {
      const status = data.integrations.find(s => s.key === adapter.key);
      return <div key={adapter.key} className="integration">
        <div className="row">
          <strong>{adapter.title}</strong>
          <span className={"signal " + (!status ? "" : status.state === "ready" ? "ok" : "uncertain")}>
            {status ? states[status.state] : "Off"}
          </span>
        </div>
        <p>{adapter.description}</p>
        <small>{source ? "Interface " + source : "Simulated data · No hardware access"} · Every {adapter.interval}s</small>
        <label><input name="integrations" type="checkbox" value={adapter.key}
          defaultChecked={enabled.includes(adapter.key)} /> Enable {adapter.title.toLowerCase()}</label>
        {status && <Readings adapter={adapter} status={status} />}
      </div>;
    })}
    {catalog.some(adapter => !enabled.includes(adapter.key)) &&
      <label><input type="checkbox" name="integration_consent" /> I authorize newly enabled integrations to read the data listed above.</label>}
    <small>Turning off a source clears its saved reading. No additional consent is needed to disable it.</small>
  </>;
}
