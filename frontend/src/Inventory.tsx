import { Modal } from "./Modal.tsx";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { availability, managementHeaders, read, stamp, type Device, type InventoryPage, type Overview } from "./data.ts";
import { Diagnostics } from "./Diagnostics.tsx";

type Detail = Device & {
  observations: { observed_at: string; ip: string; previous_ip: string | null;
    hostname: string | null; source: string }[];
  checks: { id: number; checked_at: string; ip: string; status: string; reason: string | null }[];
  changes: { changed_at: string; display_name: string; label: string; category: string; trust_status: string; monitored: boolean }[];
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

function Edit({ device, monitoring, services, refresh, close }: {
  close: () => void;
  services: InventoryPage["services"];
  device: Device; monitoring: boolean; refresh: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [message, report] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const links = values.getAll("service").map(Number);
    setSaving(true);
    report("");
    try {
      const response = await fetch("/api/v1/devices/" + device.id, {
        method: "PATCH", redirect: "error", signal: AbortSignal.timeout(8000),
        headers: { ...managementHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: values.get("name"), label: values.get("label"), trust_status: values.get("trust"),
          category: values.get("category"), monitored: values.has("monitor"),
          link_services: links.filter(id => !device.service_ids.includes(id)),
          unlink_services: services.filter(s => device.service_ids.includes(s.id) && !links.includes(s.id))
            .map(s => s.id),
        }),
      });
      if (response.ok) {
        report("Saved.");
        refresh();
      } else if (response.status === 409) {
        const { error } = await response.json();
        report(error === "monitor_limit" ? "The limit is eight monitored devices." :
          error === "service_device_limit" ? "A service can link to at most 32 devices." :
          "A service changed. Reopen the device and try again.");
      }
      else if (response.status === 405) report("Update the LAN proxy to allow device edits.");
      else if (response.status === 422) report("Check the name, category and label. Use printable characters.");
      else report("Edit denied. Check the monitoring settings.");
    } catch {
      report("Could not confirm the change. Review the edit history.");
    } finally { setSaving(false); }
  }
  return (
    <form className="device-edit" onSubmit={submit}>
      <label>Friendly name<input name="name" required maxLength={64} defaultValue={device.display_name} /></label>
      <label>Category<input name="category" maxLength={40} list="device-categories"
        placeholder="Choose or type a category" defaultValue={device.category} /></label>
      <label>Label<input name="label" maxLength={40} placeholder="Room or group" defaultValue={device.label} /></label>
      <label>Trust<select name="trust" defaultValue={device.trust_status}>
        <option value="unknown">Unknown</option>
        <option value="approved">Approved</option>
        <option value="ignored">Ignored</option>
      </select></label>
      {(monitoring || device.monitored) && (
        <label><input type="checkbox" name="monitor" defaultChecked={device.monitored} /> Monitor replies</label>
      )}
      <fieldset className="device-links">
        <legend>Linked services</legend>
        {services.length ? services.map(s => <label key={s.id}>
          <input type="checkbox" name="service" value={s.id} defaultChecked={device.service_ids.includes(s.id)} />
          {s.name}
        </label>) : <small><a href="#services" onClick={close}>Add a monitored service</a> to link it here.</small>}
      </fieldset>
      <button disabled={saving}>Save device</button>
      <small role="status">{message}</small>
    </form>
  );
}

const size = 6;
function DeviceDetails({ device, data, services, saved, close }: {
  close: () => void;
  device: Device; data: Overview; services: InventoryPage["services"]; saved: () => void;
}) {
  const [view, setView] = useState("Details");
  const [detail, show] = useState<Detail>();
  const [page, setPage] = useState(0);
  const [failed, fail] = useState(false);
  useEffect(() => {
    let active = true;
    read<Detail>("devices/" + device.id + "?limit=" + (size + 1) + "&offset=" + size * page)
      .then(value => { if (active) { show(value); fail(false); } })
      .catch(() => { if (active) fail(true); });
    return () => { active = false; };
  }, [device, page]);
  if (!detail) return <p>{failed ? "Device details unavailable." : "Loading device…"}</p>;
  const more = [detail.checks, detail.observations, detail.changes].some(list => list.length > size);
  return (
    <div className="device-details">
      <div className="row device-views" role="group" aria-label="Device views">
        {["Details", "Diagnostics", "History"].map(name =>
          <button key={name} aria-pressed={view === name} onClick={() => setView(name)}>{name}</button>)}
      </div>
      {failed && <p role="alert">Could not refresh device details.</p>}
      <div hidden={view !== "Details"}>
        <small>First observed {stamp(detail.first_seen)}</small>
        <small>Device #{detail.id} · {detail.interface} · {detail.mac} · Last IP {detail.ip}</small>
        <p>{detail.hostname || "No hostname"} · {detail.vendor_hint || "No manufacturer hint"}</p>
        <small>Names and manufacturer hints can be misleading. A cached address or missed ping alone cannot establish availability.</small>
        {data.device_edits
          ? <Edit key={JSON.stringify([detail.display_name, detail.category, detail.label,
              detail.trust_status, detail.monitored, detail.service_ids])} device={detail} services={services} monitoring={data.monitoring}
              refresh={saved} close={close} />
          : <p>Editing unavailable. Refresh your session.</p>}
        {!data.monitoring && <small>Device checks are disabled in the live configuration.</small>}
      </div>
      <div hidden={view !== "Diagnostics"}>
        <Diagnostics key={detail.service_ids.join(",")} device={detail} checks={detail.checks.slice(0, size)} />
      </div>
      <div hidden={view !== "History"}>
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
            <li key={c.changed_at}><time>{stamp(c.changed_at)}</time><span>{c.display_name}{c.category && " · " + c.category}{c.label && " · " + c.label}</span>
              <span>{c.trust_status} · {c.monitored ? "monitored" : "unmonitored"}</span></li>
          ))}</ul>
        </details>}
        {(page > 0 || more) && <div className="row pager">
          <button disabled={!page} onClick={() => setPage(page - 1)}>Newer history</button>
          <button disabled={!more} onClick={() => setPage(page + 1)}>Older history</button>
        </div>}
      </div>
    </div>
  );
}

const pageSize = 20;
const suggestions = ["Computer", "Phone", "Tablet", "Network equipment", "TV & media", "Smart home",
  "Fitness", "Camera", "Printer", "Game console", "Other"];
const empty = { q: "", category: "", trust: "", monitored: "", service: "" };

export function Inventory({ data, refresh, viewService }: {
  data: Overview; refresh: () => void; viewService: (id: number) => void;
}) {
  const [filters, filter] = useState(empty);
  const [page, setPage] = useState(0);
  const [selected, select] = useState<Device>();
  const [result, setResult] = useState<InventoryPage>();
  const [failed, fail] = useState(false);
  const [message, report] = useState("");
  const devices = result?.items ?? [];
  const services = result?.services ?? [];
  const categories = result?.categories ?? [];
  const total = result?.total ?? 0;
  const current = devices.find(d => d.id === selected?.id) ?? selected;
  const close = () => select(undefined);
  const filtered = Object.values(filters).some(Boolean);
  function change(next: typeof filters, index = 0) {
    select(undefined);
    report("");
    filter(next);
    setPage(index);
  }
  function update(key: keyof typeof filters, value: string) {
    change({ ...filters, [key]: value });
  }
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({ limit: String(pageSize), offset: String(pageSize * page) });
    for (const [key, value] of Object.entries(filters)) {
      if (value) params.set(key, key === "category" ? value.slice(1) : value);
    }
    const timer = window.setTimeout(() => {
      read<InventoryPage>("devices/inventory?" + params).then(next => {
        if (!active) return;
        if (page && page * pageSize >= next.total) {
          setPage(Math.max(0, Math.ceil(next.total / pageSize) - 1));
          return;
        }
        setResult(next);
        fail(false);
      }).catch(() => { if (active) fail(true); });
    }, filters.q ? 200 : 0);
    return () => { active = false; window.clearTimeout(timer); };
  }, [filters, page, data]);
  return (
    <section className="inventory" id="devices">
      <div className="row">
        <h2>Device inventory <em>{data.device_count}</em></h2>
        <Alerts data={data} />
      </div>
      <p>{data.mode === "fixture" ? "Simulated devices and checks" :
        !data.discovery ? "Discovery is off. Enable it in Settings → Devices." :
        "IPv4 neighbor cache · " + data.arp_target_count + " discovery targets · mDNS " +
          (data.mdns ? "on" : "off")}</p>
      <div className="inventory-filters" role="search" aria-label="Device inventory">
        <label>Search devices<input type="search" maxLength={100} value={filters.q}
          placeholder="Name, IP, MAC, label, vendor or service" onChange={e => update("q", e.target.value)} /></label>
        <label>Category<select value={filters.category} onChange={e => update("category", e.target.value)}>
          <option value="">All categories</option><option value=":">Uncategorized</option>
          {categories.map(c => <option key={c} value={":" + c}>{c}</option>)}
        </select></label>
        <label>Trust<select value={filters.trust} onChange={e => update("trust", e.target.value)}>
          <option value="">Any trust</option><option value="approved">Approved</option>
          <option value="unknown">Unknown</option><option value="ignored">Ignored</option>
        </select></label>
        <label>Monitoring<select value={filters.monitored} onChange={e => update("monitored", e.target.value)}>
          <option value="">All devices</option><option value="true">Monitored</option>
          <option value="false">Unmonitored</option>
        </select></label>
        <label>Service<select value={filters.service} onChange={e => update("service", e.target.value)}>
          <option value="">Any service</option>
          {services.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select></label>
      </div>
      <div className="row">
        <small role="status">{message} {result ? total + " of " + data.device_count + " devices" : "Loading inventory…"}</small>
        {filtered && <button onClick={() => change(empty)}>Clear filters</button>}
      </div>
      {failed && <p role="alert">Could not refresh inventory. Displayed results may be stale.</p>}
      {devices.length > 0 && <>
        <small>Choose a device to edit or view its history. Search an exact former IP to find retained observations.</small>
        <div className="scroll">
          <table>
            <thead><tr>{["Device", "Category & services", "Last IPv4", "MAC address", "Trust", "Last observed", "Reachability"].map(h =>
              <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{devices.map(d => (
              <tr key={d.id} onClick={event => {
                if ((event.target as Element).closest("a, button") || window.getSelection()?.toString()) return;
                event.currentTarget.querySelector("button")?.click();
              }}>
                <td><button aria-haspopup="dialog" onClick={event => {
                  event.currentTarget.focus({ preventScroll: true });
                  select(d);
                }}>
                  {d.display_name}</button><small>#{d.id} · {d.label || d.hostname || d.vendor_hint || d.interface}</small></td>
                <td>{d.category || "Uncategorized"}
                  {services.filter(s => d.service_ids.includes(s.id)).map(s =>
                    <small key={s.id}><a href={"#service-" + s.id} onClick={event => {
                      if (!event.metaKey && !event.ctrlKey && !event.shiftKey) viewService(s.id);
                    }}>{s.name}</a></small>)}</td>
                <td>{d.ip}<small>{d.interface}</small>
                  {result?.address_query && result.address_query !== d.ip &&
                    <small className="previous-address">Formerly {result.address_query}</small>}</td>
                <td>{d.mac}</td><td>{d.trust_status}</td><td>{stamp(d.last_seen)}</td>
                <td><span className={d.alert ? "badge open" : "badge"}>{availability(d, data)}</span>
                  {d.checked_at && <small>{stamp(d.checked_at)}</small>}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </>}
      {result && !devices.length && <p>{filtered ? "No devices match these filters." : "No eligible neighbors observed yet."}</p>}
      {current && <Modal title={current.display_name} close={close}>
        <datalist id="device-categories">
          {[...new Set([...categories, ...suggestions])].map(c => <option key={c} value={c} />)}
        </datalist>
        <DeviceDetails device={current} data={data} services={services} close={close}
          saved={() => { close(); report("Device saved."); refresh(); }} />
      </Modal>}
      {total > pageSize && <div className="row pager">
        <button disabled={!page} onClick={() => change(filters, page - 1)}>Previous</button>
        <small>Page {page + 1} of {Math.ceil(total / pageSize)}</small>
        <button disabled={(page + 1) * pageSize >= total}
          onClick={() => change(filters, page + 1)}>Next</button>
      </div>}
    </section>
  );
}
