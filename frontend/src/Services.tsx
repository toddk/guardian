import { useEffect, useRef, useState, type FormEvent } from "react";
import { managementHeaders, read, serviceAssessment, stamp, type Device, type InventoryPage, type Overview } from "./data.ts";

type Check = {
  source: string; status: string; checked: string; detail: string; latency_ms: number | null;
};
type Service = {
  id: number; name: string; website: string; provider: string; status_host: string;
  minutes: number; devices: number[]; latest: Check[];
  notify_outage: boolean; notify_recovery: boolean; opened: number | null; recovered: number | null;
};

const Services: React.FC<{ data: Overview; refresh: () => void }> = ({ data, refresh }) => {
  const [searchQuery, setSearchQuery] = useState<string>("");

  const handleSearchChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    setSearchQuery(event.target.value);
  };

  const [rows, show] = useState<Service[]>([]);
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const list = await read<Service[]>("services");
        if (active) show(list);
      } catch { if (active) fail(true); }
    }
    load();
    return () => { active = false; };
  }, [data, editor, selected, offset, alerts]);

  const filteredServices = rows.filter(service =>
    service.name.toLowerCase().includes(searchQuery.toLowerCase())
  );

  return (
    <section className="services" id="services">
      <div className="row">
        <h2>Monitored services <em>{filteredServices.length}</em></h2>
        {data.service_alerts_enabled && filteredServices.length > 0 && "Notification" in window && <button aria-pressed={alerts}
          onClick={toggleAlerts}>
          {alerts ? "Disable" : "Enable"} service alerts for this tab</button>}
        {data.device_edits && editor === undefined && <button onClick={() => edit(0)}>Add service</button>}
      </div>
      {failed && <p role="alert">Service updates unavailable. Displayed results may be stale.</p>}
      {denied && <small role="alert">Notifications unavailable. Review service changes in Incidents.</small>}
      {!filteredServices.length && !failed && <p>Track website access and provider reports independently.</p>}
      {editor !== undefined && (!editor || item) &&
        <Editor key={editor} item={item} live={data.mode === "live"} done={() => { edit(undefined); refresh(); }} />}
      {filteredServices.map(s => <article key={s.id} id={"service-" + s.id}>
        <div className="fields">
          <div><strong>{s.name}</strong><small>{[s.website, s.status_host].filter(Boolean).join(" · ")}</small>
            <small>Every {s.minutes} min · {s.devices.length} linked devices</small></div>
          {s.latest.length ? s.latest.map(c => <Result key={c.source} check={c} />) : <small>Awaiting checks</small>}
          <div><button aria-expanded={selected === s.id} onClick={() => {
            setHistory([]); page(0); select(selected === s.id ? undefined : s.id);
          }}>History</button> {data.device_edits && <button onClick={() => edit(s.id)}>Edit</button>}</div>
        </div>
        {!failed && <small className="assessment">{serviceAssessment(s.latest, data)}</small>}
        {selected === s.id && <div className="comparison">
          {history.slice(0, 10).map((c, i) => <Result key={i} check={c} />)}
          <button disabled={!offset} onClick={() => page(offset-10)}>Newer</button>
          <button disabled={history.length <= 10} onClick={() => page(offset+10)}>Older</button>
        </div>}
      </article>)}
      {!!filteredServices.length && <small>Website checks measure access from Guardian. Provider reports can lag or affect only some features.</small>}
    </section>
  );
};

function Result({ check }: { check: Check }) {
  return <div>
    <strong>{check.source} · {check.status.replaceAll("_", " ")}</strong>
    <small>{stamp(check.checked)} {check.latency_ms != null && " · " + check.latency_ms + " ms"}</small>
    {check.detail && <small>{check.detail}</small>}
  </div>;
}

function Editor({ item, live, done }: { item?: Service; live: boolean; done: () => void }) {
  const [devices, show] = useState<Device[]>([]);
  const [query, search] = useState("");
  const [devicePage, setDevicePage] = useState(0);
  const [linked, link] = useState(item?.devices ?? []);
  const [provider, choose] = useState(item?.provider ?? "statuspage");
  const [error, report] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      read<InventoryPage>("devices/inventory?limit=51&offset=" + devicePage * 50 + "&q=" + encodeURIComponent(query))
        .then(rows => { if (active) show(rows.items); })
        .catch(() => { if (active) report("Device list unavailable."); });
    }, 200);
    return () => { active = false; window.clearTimeout(timer); };
  }, [devicePage, query]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const remove = (event.nativeEvent as SubmitEvent).submitter?.id === "remove-service";
    if (remove && !confirm("Remove this service and its check history? Incident and edit records follow retention settings.")) return;
    const host = (field: string) => String(values.get(field)).trim().toLowerCase();
    const payload = { name: values.get("name"), website: host("website"), provider,
      status_host: host("status_host"), minutes: Number(values.get("minutes")), devices: linked,
      notify_outage: values.has("outage"), notify_recovery: values.has("recovery") };
    setBusy(true);
    try {
      const headers = managementHeaders();
      if (values.has("authorize")) headers["X-Guardian-Authorize"] = "monitor";
      const path = "/api/v1/services" + (item ? "/" + item.id : "") + (remove ? "/remove" : "");
      const response = await fetch(path, {
        method: item && !remove ? "PATCH" : "POST", redirect: "error",
        signal: AbortSignal.timeout(8000), headers: { ...headers, "Content-Type": "application/json" },
        body: remove ? undefined : JSON.stringify(payload),
      });
      if (response.ok) done();
      else if (response.status === 422) report("Check the name, devices and destinations. Enter at least one hostname without a URL, port or path.");
      else if (response.status === 409) report("Guardian supports up to 20 services.");
      else report("Request denied. Check the LAN proxy configuration.");
    } catch { report("Could not confirm the change. Refresh before retrying."); }
    finally { setBusy(false); }
  }
  return <form onSubmit={submit}>
    <h3>{item ? "Edit service" : "Add service"}</h3>
    <small>Choose a website, a status source or both. Changing destinations clears prior check history.</small>
    <div className="fields">
      <label>Name<input name="name" required maxLength={64} defaultValue={item?.name} /></label>
      <label>Website hostname<input name="website" placeholder="www.example.com" defaultValue={item?.website} /></label>
      <label>Status source<select value={provider} onChange={e => choose(e.target.value)}>
        <option value="statuspage">Atlassian Statuspage</option>
        <option value="rss">RSS · /history.rss</option><option value="atom">Atom · /history.atom</option>
        <option value="isdown">IsDown · subscription</option>
      </select></label>
      <label>{provider === "isdown" ? "IsDown service slug" : "Status hostname"}
        <input name="status_host" key={provider} placeholder={provider === "isdown" ? "example" : "status.example.com"}
          defaultValue={provider === item?.provider ? item.status_host : ""} /></label>
      <label>Interval in minutes<input name="minutes" type="number" required min={2} max={1440} defaultValue={item?.minutes ?? 5} /></label>
    </div>
    <details><summary>Linked devices ({linked.length})</summary>
      <label>Find a device<input type="search" value={query} maxLength={100}
        onChange={e => { search(e.target.value); setDevicePage(0); }} /></label>
      <div className="links">{devices.slice(0, 50).map(d => <label key={d.id}>
        <input type="checkbox" checked={linked.includes(d.id)} onChange={e =>
          link(e.target.checked ? [...linked, d.id] : linked.filter(id => id !== d.id))} />
        {d.display_name} · #{d.id} · {d.ip} · {d.mac}
      </label>)}</div>
      {(devicePage > 0 || devices.length > 50) && <>
        <button type="button" disabled={!devicePage} onClick={() => setDevicePage(devicePage-1)}>Previous devices</button>
        <button type="button" disabled={devices.length <= 50} onClick={() => setDevicePage(devicePage+1)}>More devices</button>
      </>}
    </details>
    <label><input name="outage" type="checkbox" defaultChecked={item?.notify_outage} /> Notify on disruption</label>
    <label><input name="recovery" type="checkbox" defaultChecked={item?.notify_recovery} /> Notify on recovery</label>
    {live && <label><input type="checkbox" name="authorize" required /> I authorize recurring DNS and HTTPS checks for these destinations{provider === "isdown" && " including isdown.app"}.</label>}
    <div className="row">
      <button disabled={busy}>Save service</button>
      {item && <button disabled={busy} id="remove-service" formNoValidate>Remove</button>}
      <button type="button" onClick={done}>Cancel</button>
    </div>
    <small role="alert">{error}</small>
  </form>;
}

export function Services({ data, refresh }: { data: Overview; refresh: () => void }) {
  const [rows, show] = useState<Service[]>([]);
  const [editor, edit] = useState<number>();
  const [selected, select] = useState<number>();
  const [history, setHistory] = useState<Check[]>([]);
  const [offset, page] = useState(0);
  const [failed, fail] = useState(false);
  const [alerts, enable] = useState(false);
  const [denied, setDenied] = useState(false);
  async function toggleAlerts() {
    if (alerts) return enable(false);
    try {
      if (await Notification.requestPermission() === "granted") {
        setDenied(false);
        enable(true);
        return;
      }
    } catch { /* Some browsers disable desktop notifications. */ }
    setDenied(true);
  }
  const previous = useRef<Service[]>([]);
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const list = await read<Service[]>("services");
        if (!active) return;
        if (alerts && data.service_alerts_enabled) for (const s of list) {
          const old = previous.current.find(row => row.id === s.id);
          if (!old) continue;
          for (const phase of ["opened", "recovered"] as const) {
            if (s[phase] && s[phase] !== old[phase] && (phase === "opened" ? s.notify_outage : s.notify_recovery)) {
              try { new Notification((data.mode === "fixture" ? "Fixture · " : "") + "Guardian service incident " + phase,
                { body: "Open Guardian to review the recorded checks.", tag: "service-" + s[phase] }); }
              catch { enable(false); setDenied(true); }
            }
          }
        }
        previous.current = list;
        show(list);
        if (selected) {
          const checks = await read<Check[]>("services/" + selected + "/history?limit=11&offset=" + offset);
          if (active) setHistory(checks);
        }
        if (active) fail(false);
      } catch { if (active) fail(true); }
    }
    load();
    return () => { active = false; };
  }, [data, editor, selected, offset, alerts]);
  const item = rows.find(s => s.id === editor);
  return <section className="services" id="services">
    <div className="row">
      <h2>Monitored services <em>{rows.length}</em></h2>
      {data.service_alerts_enabled && rows.length > 0 && "Notification" in window && <button aria-pressed={alerts}
        onClick={toggleAlerts}>
        {alerts ? "Disable" : "Enable"} service alerts for this tab</button>}
      {data.device_edits && editor === undefined && <button onClick={() => edit(0)}>Add service</button>}
    </div>
    {failed && <p role="alert">Service updates unavailable. Displayed results may be stale.</p>}
    {denied && <small role="alert">Notifications unavailable. Review service changes in Incidents.</small>}
    {!rows.length && !failed && <p>Track website access and provider reports independently.</p>}
    {editor !== undefined && (!editor || item) &&
      <Editor key={editor} item={item} live={data.mode === "live"} done={() => { edit(undefined); refresh(); }} />}
    {rows.map(s => <article key={s.id} id={"service-" + s.id}>
      <div className="fields">
        <div><strong>{s.name}</strong><small>{[s.website, s.status_host].filter(Boolean).join(" · ")}</small>
          <small>Every {s.minutes} min · {s.devices.length} linked devices</small></div>
        {s.latest.length ? s.latest.map(c => <Result key={c.source} check={c} />) : <small>Awaiting checks</small>}
        <div><button aria-expanded={selected === s.id} onClick={() => {
          setHistory([]); page(0); select(selected === s.id ? undefined : s.id);
        }}>History</button> {data.device_edits && <button onClick={() => edit(s.id)}>Edit</button>}</div>
      </div>
      {!failed && <small className="assessment">{serviceAssessment(s.latest, data)}</small>}
      {selected === s.id && <div className="comparison">
        {history.slice(0, 10).map((c, i) => <Result key={i} check={c} />)}
        <button disabled={!offset} onClick={() => page(offset-10)}>Newer</button>
        <button disabled={history.length <= 10} onClick={() => page(offset+10)}>Older</button>
      </div>}
    </article>)}
    {!!rows.length && <small>Website checks measure access from Guardian. Provider reports can lag or affect only some features.</small>}
  </section>;
}
