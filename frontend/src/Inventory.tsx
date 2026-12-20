import { useEffect, useRef, useState, type FormEvent } from "react";
import { availability, managementHeaders, read, stamp, type Device, type Overview } from "./data.ts";
import { Diagnostics } from "./Diagnostics.tsx";
import { ManagementToken } from "./Administration.tsx";

type Detail = Device & {
  observations: { observed_at: string; ip: string; previous_ip: string | null;
    hostname: string | null; source: string }[];
  checks: { id: number; checked_at: string; ip: string; status: string; reason: string | null }[];
  changes: { changed_at: string; display_name: string; label: string; trust_status: string; monitored: boolean }[];
};

function Alerts({ data }: { data: Overview }) {
  const [enabled, enable] = useState(false);
  const [message, report] = useState("");
  const previous = useRef(data.device_alerts);
  useEffect(() => {
    const fresh = data.device_alerts.filter(id => !previous.current.includes(id));
    previous.current = data.device_alerts;
    if (data.device_alerts_enabled && enabled && fresh.length) {
      try {
        new Notification((data.mode === "fixture" ? "Fixture · " : "") + "Guardian device alert", {
          body: "Repeated missed replies. Open Guardian to review the evidence.",
          tag: "guardian-" + fresh[0],
        });
      } catch {
        enable(false);
        report("Desktop notifications unavailable. Alerts remain in Incidents.");
      }
    }
  }, [data, enabled]);
  async function toggle() {
    if (enabled) return enable(false);
    try {
      if (await Notification.requestPermission() === "granted") {
        report("");
        enable(true);
        return;
      }
    } catch { /* Dashboard notifications still work. */ }
    report("Desktop notifications unavailable. Alerts remain in Incidents.");
  }
  return (
    <>
      {data.device_alerts_enabled && data.monitoring && "Notification" in window && (
        <button aria-pressed={enabled} onClick={toggle}>
          {enabled ? "Disable desktop alerts" : "Enable desktop alerts for this tab"}
        </button>
      )}
      {message && <small>{message}</small>}
      <small role="status" className="error">
        {data.device_alerts.length > 0 && data.device_alerts.length + (data.device_alerts.length === 1 ? " device alert" : " device alerts") + " · Review Incidents above"}
      </small>
    </>
  );
}

function Edit({ device, monitoring, refresh }: {
  device: Device; monitoring: boolean; refresh: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [message, report] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const token = String(values.get("token") ?? "");
    const field = form.querySelector<HTMLInputElement>('[name="token"]');
    if (field) field.value = "";
    setSaving(true);
    report("");
    try {
      const response = await fetch("/api/v1/devices/" + device.id, {
        method: "PATCH", redirect: "error", signal: AbortSignal.timeout(8000),
        headers: { ...managementHeaders(location.protocol, token), "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: values.get("name"), label: values.get("label"), trust_status: values.get("trust"),
          monitored: values.has("monitor"),
        }),
      });
      if (response.ok) {
        report("Saved.");
        refresh();
      } else if (response.status === 409) report("The limit is eight monitored devices.");
      else if (response.status === 405) report("Update the LAN proxy to allow device edits.");
      else if (response.status === 422) report("Enter a printable device name of 1–64 characters.");
      else report("Edit denied. Check the management token and monitoring settings.");
    } catch {
      report("Could not confirm the change. Review the edit history.");
    } finally { setSaving(false); }
  }
  return (
    <form onSubmit={submit}>
      <label>Friendly name<input name="name" required maxLength={64} defaultValue={device.display_name} /></label>
      <label>Label<input name="label" maxLength={40} placeholder="Room or group" defaultValue={device.label} /></label>
      <label>Trust<select name="trust" defaultValue={device.trust_status}>
        <option value="unknown">Unknown</option>
        <option value="approved">Approved</option>
        <option value="ignored">Ignored</option>
      </select></label>
      {(monitoring || device.monitored) && (
        <label><input type="checkbox" name="monitor" defaultChecked={device.monitored} /> Monitor replies</label>
      )}
      <ManagementToken />
      <button disabled={saving}>Save device</button>
      <small role="status">{message}</small>
    </form>
  );
}

const size = 6;
function History({ device, data }: { device: Device; data: Overview }) {
  const panel = useRef<HTMLDivElement>(null);
  const [detail, show] = useState<Detail>();
  const [page, setPage] = useState(0);
  const [reload, refresh] = useState(0);
  const [failed, fail] = useState(false);
  useEffect(() => {
    let active = true;
    read<Detail>("devices/" + device.id + "?limit=" + (size + 1) + "&offset=" + size * page)
      .then(value => { if (active) { show(value); fail(false); } })
      .catch(() => { if (active) fail(true); });
    return () => { active = false; };
  }, [device, page, reload]);
  const ready = !!detail;
  useEffect(() => {
    if (ready) panel.current?.scrollIntoView({ block: "nearest" });
  }, [ready]);
  if (!detail) return <p>{failed ? "Device details unavailable." : "Loading device…"}</p>;
  const more = [detail.checks, detail.observations, detail.changes].some(list => list.length > size);
  return (
    <div ref={panel} className="incident-detail">
      <div className="row">
        <strong>{detail.display_name} · {detail.trust_status}{detail.label && " · " + detail.label}</strong>
        <small>First observed {stamp(detail.first_seen)}</small>
      </div>
      <p>{detail.hostname || "No hostname"} · {detail.vendor_hint || "No manufacturer hint"}</p>
      <small>Names and manufacturer hints can be misleading. A cached address or missed ping alone cannot establish availability.</small>
      <Diagnostics device={detail} checks={detail.checks.slice(0, size)} />
      {data.device_edits
        ? <Edit device={detail} monitoring={data.monitoring} refresh={() => { setPage(0); refresh(n => n + 1); }} />
        : <p>Read only. Open Settings to sign in or create an administrator.</p>}
      {!data.monitoring && <small>Device checks are disabled in the live configuration.</small>}
      {failed && <p role="alert">Could not refresh device details.</p>}
      <h3>Observations and address changes</h3>
      <ul className="evidence">
        {detail.observations.slice(0, size).map((o, i) => (
          <li key={i}><time>{stamp(o.observed_at)}</time><span>
            {o.previous_ip && o.previous_ip !== o.ip && <strong>{o.previous_ip} → </strong>}
            {o.ip} {o.hostname}</span><span>{o.source}</span></li>
        ))}
      </ul>
      {detail.checks.length > 0 && <>
        <h3>Reachability checks</h3>
        <ul className="evidence">{detail.checks.slice(0, size).map(c => (
          <li key={c.checked_at}><time>{stamp(c.checked_at)}</time><span>{c.ip}</span>
            <span>{c.status} {c.reason}</span></li>
        ))}</ul>
      </>}
      {detail.changes.length > 0 && <details>
        <summary>Device edit history</summary>
        <ul className="evidence">{detail.changes.slice(0, size).map(c => (
          <li key={c.changed_at}><time>{stamp(c.changed_at)}</time><span>{c.display_name}{c.label && " · " + c.label}</span>
            <span>{c.trust_status} · {c.monitored ? "monitored" : "unmonitored"}</span></li>
        ))}</ul>
      </details>}
      {(page > 0 || more) && <div className="row pager">
        <button disabled={!page} onClick={() => setPage(page - 1)}>Newer history</button>
        <button disabled={!more} onClick={() => setPage(page + 1)}>Older history</button>
      </div>}
    </div>
  );
}

export function Inventory({ devices, data, page, pageSize, setPage }: {
  devices: Device[]; data: Overview; page: number; pageSize: number; setPage: (n: number) => void;
}) {
  const [selected, select] = useState<number>();
  const current = devices.find(d => d.id === selected);
  return (
    <section className="inventory" id="devices">
      <div className="row">
        <h2>Device inventory <em>{data.device_count}</em></h2>
        <Alerts data={data} />
      </div>
      <p>{data.mode === "fixture" ? "Simulated devices and checks" :
        !data.discovery ? "Discovery is off. Set live.discovery to true on the Pi and reapply the configuration." :
        "IPv4 neighbor cache · " + data.arp_target_count + " discovery targets · mDNS " +
          (data.mdns ? "on" : "off")}</p>
      {devices.length > 0 && <>
        <small>Select a device for history and settings. Times are local.</small>
        <div className="scroll">
          <table>
            <thead><tr>{["Device", "IPv4", "MAC address", "Trust", "Last observed", "Reachability"].map(h =>
              <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{devices.map(d => (
              <tr key={d.id}>
                <td><button aria-expanded={selected === d.id}
                  onClick={() => select(selected === d.id ? undefined : d.id)}>
                  {d.display_name}</button><small>{d.label || d.hostname || d.vendor_hint}</small></td>
                <td>{d.ip}<small>{d.interface}</small></td>
                <td>{d.mac}</td><td>{d.trust_status}</td><td>{stamp(d.last_seen)}</td>
                <td><span className={d.alert ? "badge open" : "badge"}>{availability(d, data)}</span>
                  {d.checked_at && <small>{stamp(d.checked_at)}</small>}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </>}
      {!devices.length && data.discovery && <p>No eligible neighbors observed yet.</p>}
      {current && <History key={current.id} device={current} data={data} />}
      {data.device_count > pageSize && <div className="row pager">
        <button disabled={!page} onClick={() => { select(undefined); setPage(page - 1); }}>Previous</button>
        <small>Page {page + 1}</small>
        <button disabled={(page + 1) * pageSize >= data.device_count}
          onClick={() => { select(undefined); setPage(page + 1); }}>Next</button>
      </div>}
    </section>
  );
}
