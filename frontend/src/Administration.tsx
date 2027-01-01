import { useEffect, useState, type FormEvent } from "react";
import { Integrations, type Integration } from "./Integrations.tsx";
import { Modal } from "./Modal.tsx";
import { buildLabel, managementHeaders, read, stamp, type Overview } from "./data.ts";

export type Access = Pick<Overview, "enrolled" | "signed_in">;

type Values = Record<string, string | number | boolean | string[]>;
type UpdateCheck = {
  started: string; finished: string; available: number | null;
  outcome: "installed" | "unchanged" | "failed" | "quarantined" | "recovered";
  stage: string; reason: string | null;
};

type Panel = {
  integrations: Integration[];
  revision: number;
  values: Values;
  interface: string | null;
  gateway: string | null;
  resolver: string | null;
  used_bytes: number;
  free_bytes: number;
  deployment: null | { run: number | null; pending: boolean; failed: boolean;
    checks?: UpdateCheck[]; last_backup: string | null; recorded: string };
  events: { action: string; occurred: string; fields: string[] }[];
};

function updateResult(check: UpdateCheck) {
  if (check.outcome !== "failed") return ({
    installed: "Installed", unchanged: "Already current", quarantined: "Release quarantined",
    recovered: "Recovery completed",
  })[check.outcome];
  const reason = check.reason === "dns" ? "DNS lookup failed" :
    check.reason === "missing_signature" ? "Signature unavailable" :
    check.reason === "timeout" ? "Timed out" : "Failed";
  return reason + " during " + check.stage;
}

function Updates({ data, deployment, reload }: {
  data: Overview; deployment: Panel["deployment"]; reload: () => void;
}) {
  const checks = deployment?.checks ?? [];
  const latest = checks[0];
  const known = checks.find(c => c.available != null);
  return <>
    <div className="row"><h3>Software updates</h3><button onClick={reload}>Refresh status</button></div>
    <p>{buildLabel(data)} · {data.mode}</p>
    {!deployment ? <p>Host status unavailable. Managed installations need the updater status mount.</p> : <>
      <p>Accepted build {deployment.run ?? "pending"} · {deployment.pending ? "Update pending" :
        deployment.failed ? "Release quarantined" : "No pending update"}</p>
      {latest ? <>
        <p>Last known stable build {known?.available ?? "unknown"}
          {known && <small>Verified {stamp(known.finished)}</small>}</p>
        <strong>{updateResult(latest)}</strong>
        <small>Last check {stamp(latest.finished)}</small>
        {Date.now() - Date.parse(latest.finished) > 3600000 &&
          <p>Last check over an hour ago. Check guardian-update.timer on the host.</p>}
        {latest.outcome === "failed" && <p>{latest.reason === "dns"
          ? "Review DNS results and access restrictions on the Pi."
          : "Review the guardian-update.service journal on the host."}</p>}
        <details><summary>Update history ({checks.length})</summary>
          {checks.map(c => <p key={c.started}>{updateResult(c)}{c.available && " · Build " + c.available}
            <small>{stamp(c.started)} · {Math.max(0, Math.round((Date.parse(c.finished)-Date.parse(c.started))/1000))} s</small>
          </p>)}
        </details>
      </> : <small>Status recorded {stamp(deployment.recorded)}. History requires the updated host updater and a completed check.</small>}
    </>}
  </>;
}

const errors: Record<string, string> = {
  invalid_credentials: "Check your password or one-time code. Codes expire after ten minutes.",
  login_required: "Session expired. Sign in again.",
  settings_changed: "Settings changed elsewhere. Reopen Settings before saving.",
  confirm_integrations: "Confirm authorization before enabling a new integration.",
  confirm_network: "Confirm authorization for network targets and discovery.",
  confirm_ollama: "Confirm permission to send minimized evidence to the local Ollama server.",
  confirm_muse: "Confirm permission to send minimized evidence to the local Muse Inference server.",
  confirm_cloud: "Confirm cloud use and possible charges.",
  confirm_expiry: "Confirm that older records may be removed.",
  invalid_settings: "Check the time zone, targets and intervals. Active discovery needs inventory collection every 60 seconds or longer.",
  try_again_later: "Too many attempts. Wait one minute before retrying.",
  choose_a_different_password: "Choose a distinct administrator password.",
};

async function send(action: string, body: object) {
  const response = await fetch("/api/v1/admin/" + action, {
    method: "POST", redirect: "error", signal: AbortSignal.timeout(10000),
    headers: { ...managementHeaders(), "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (response.ok) return;
  const info = await response.json().catch(() => ({}));
  throw Error(errors[info.error] ?? (response.status === 403
    ? "Request blocked. Check that the Guardian HTTPS proxy has been updated."
    : "Could not save. Check the entries and try again."));
}

export function Credentials({ data, refresh }: { data: Access; refresh: () => void }) {
  const [recover, reset] = useState(false);
  const [message, report] = useState("");
  const [busy, saving] = useState(false);
  const enroll = !data.enrolled || (recover && !data.signed_in);
  const action = data.signed_in ? "password" : enroll ? "enroll" : "login";
  const title = data.signed_in ? "Change password" : enroll ?
    (recover ? "Recover administrator access" : "Create administrator") : "Sign in";
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const values = new FormData(form);
    const password = values.get("password");
    const replacement = values.get("replacement");
    if (action !== "login" && values.get("confirm") !== (replacement ?? password)) {
      report("Passwords must match.");
      return;
    }
    saving(true);
    form.reset();
    try {
      await send(action, { password, ...(enroll && { code: values.get("code") }),
        ...(replacement && { replacement }) });
      report(action === "password" ? "Password changed. Other sessions have ended." : "");
      refresh();
    } catch (err) { report(err instanceof Error ? err.message : "Request failed."); }
    finally { saving(false); }
  }
  return <form key={action} onSubmit={submit}>
    <h3>{title}</h3>
    {enroll && <>
      <p>Prove ownership once from a private terminal on the Pi. For the standard managed installation, run</p>
      <code>sudo docker exec -it guardian-managed-api-1 python -m guardian.enroll{recover ? " --recover" : ""}</code>
      <small>Native install? Run PYTHONPATH=src uv run python -m guardian.enroll{recover ? " --recover" : ""} with the API configuration.
        {!data.enrolled && " You can also use an existing management token."}</small>
      <label>One-time code<input name="code" type="password" autoComplete="one-time-code" required /></label>
    </>}
    <label>{enroll ? "New administrator password" : "Administrator password"}
      <input name="password" type="password" autoComplete={enroll ? "new-password" : "current-password"}
        required minLength={15} maxLength={128} /></label>
    {data.signed_in && <label>New password<input name="replacement" type="password"
      autoComplete="new-password" required minLength={15} maxLength={128} /></label>}
    {action !== "login" && <>
      <label>Confirm new password<input name="confirm" type="password" autoComplete="new-password" required /></label>
      <small>Use 15–128 characters. Save this password for Guardian.</small>
    </>}
    <button className="primary" disabled={busy}>{title}</button>
    {data.enrolled && !data.signed_in && <button type="button" onClick={() => { reset(!recover); report(""); }}>
      {recover ? "Back to sign in" : "Forgot password?"}</button>}
    <p role="status">{message}</p>
  </form>;
}

const groups = ["General", "Monitoring", "Integrations", "Devices", "Notifications", "Investigations", "Storage", "Security", "System"];
const bytes = (n: number) => n >= 2**30 ? (n/2**30).toFixed(1) + " GiB" : (n/2**20).toFixed(1) + " MiB";

type SettingsProps = { data: Overview; refresh: () => void; close: () => void };

function Preferences({ data, refresh, close }: SettingsProps) {
  const [panel, load] = useState<Panel>();
  const [tab, select] = useState(groups[0]);
  const [provider, choose] = useState<string>();
  const [message, report] = useState("");
  const [busy, saving] = useState(false);
  const [revision, reload] = useState(0);
  const [test, result] = useState("");
  useEffect(() => {
    let active = true;
    read<Panel>("admin/settings").then(p => { if (active) load(p); })
      .catch(() => { if (active) report("Settings unavailable. Reopen Settings to retry."); });
    return () => { active = false; };
  }, [revision]);
  if (!panel) return <p role="status">{message || "Loading settings…"}</p>;
  const { values, deployment } = panel;
  const selected = provider ?? values.agent_provider;
  const sensitive = ["Monitoring", "Integrations", "Devices", "Investigations", "Storage"].includes(tab);
  function field(key: string, label: string, min?: number, max?: number) {
    const value = values[key];
    if (typeof value === "boolean") return <label>
      <input type="checkbox" name={key} defaultChecked={value} /> {label}</label>;
    return <label>{label}<input name={key} type={typeof value === "number" ? "number" : "text"}
      min={min} max={max} step={["agent_seconds", "timeout_seconds"].includes(key) ? 0.1 : 1}
      required={typeof value === "number" || key === "appliance"}
      defaultValue={Array.isArray(value) ? value.join(", ") : String(value ?? "")} /></label>;
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const fields = new FormData(form);
    const changes: Values = {};
    for (const [key, old] of Object.entries(values)) {
      if (!form.elements.namedItem(key)) continue;
      if (key === "integrations") {
        changes[key] = fields.getAll(key).map(String);
        continue;
      }
      const value = String(fields.get(key) ?? "").trim();
      changes[key] = Array.isArray(old) ? value.split(/[\s,]+/).filter(Boolean) :
        typeof old === "boolean" ? fields.has(key) : typeof old === "number" ? Number(value) : value;
    }
    const password = form.querySelector<HTMLInputElement>('[name="password"]');
    if (password) password.value = "";
    saving(true);
    try {
      await send("settings", { revision: panel!.revision, changes, password: fields.get("password") ?? "",
        authorize_integrations: fields.has("integration_consent"),
        authorize_network: fields.has("network"), authorize_cloud: fields.has("cloud"),
        authorize_ollama: fields.has("ollama"), authorize_muse: fields.has("muse"),
        confirm_expiry: fields.has("expiry") });
      report("Saved. The worker applies changes between checks.");
      choose(undefined);
      reload(n => n+1);
      refresh();
    } catch (err) {
      if (selected === "ollama" && tab === "Investigations" && err instanceof Error && err.message === errors.invalid_settings)
        report("Check the laptop IPv4 address, local model tag and budgets. Use a host on the approved subnet other than the gateway.");
      else if (selected === "muse" && tab === "Investigations" && err instanceof Error && err.message === errors.invalid_settings)
        report("Check the laptop IPv4 address, Muse model ID and budgets. Use a host on the approved subnet other than the gateway.");
      else report(err instanceof Error ? err.message : "Request failed.");
    } finally { saving(false); }
  }
  async function notify() {
    try {
      if (await Notification.requestPermission() === "granted") {
        new Notification("Guardian notification test", { body: "Desktop alerts are available in this tab." });
        result("Test requested. Confirm that the notification appeared.");
        return;
      }
    } catch { /* Permission or browser support unavailable. */ }
    result("This browser did not allow desktop notifications.");
  }
  return <div className="preferences">
    <nav aria-label="Settings sections">
      {groups.map(group => <button key={group} disabled={busy} aria-pressed={tab === group}
        onClick={() => { select(group); choose(undefined); report(""); }}>{group}</button>)}
      <a href="#services" onClick={close}>Manage services ↓</a>
      <a href="#devices" onClick={close}>Manage devices ↓</a>
    </nav>
    <div>
      {tab === "Security" ? <Credentials data={data} refresh={refresh} /> :
      tab === "System" ? <>
        <Updates data={data} deployment={deployment} reload={() => reload(n => n+1)} />
        <h3>System health</h3>
        <p>Settings revision {panel.revision}</p>
        {data.collectors.map(c => <small key={c.job}>{c.job} · {c.stale ? "stale" : c.status} · {c.completed_at ? stamp(c.completed_at) : "waiting"}</small>)}
        <h3>Recent administrator activity</h3>
        {panel.events.map((entry, i) => <small key={i}>{stamp(entry.occurred)} · {entry.action.replaceAll("_", " ")} {entry.fields.join(", ")}</small>)}
      </> :
      <form key={tab + panel.revision} onSubmit={submit}>
        <h3>{tab}</h3>
        {tab === "General" && <>
          {field("appliance", "Appliance name")}
          {field("timezone", "Time zone (blank for browser time, or America/New_York)")}
          {field("clock_24h", "Use a 24-hour clock")}
        </>}
        {tab === "Monitoring" && <>
          <div className="numbers">
            {field("gateway_seconds", "Gateway interval (s)", 5, 3600)}
            {field("external_seconds", "External interval (s)", 10, 3600)}
            {field("inventory_seconds", "Inventory interval (s)", 10, 86400)}
            {field("timeout_seconds", "Timeout (s)", 0.5, 8)}
          </div>
          {panel.interface && field("allowed_hosts", "Two to four approved public DNS/HTTPS hostnames, comma separated")}
          {panel.interface && <>
            <h3>Network restriction detection</h3>
            <label>Direct HTTPS comparison
              <select name="restriction_control" defaultValue={String(values.restriction_control)}>
                <option value="">Off</option>
                <option value="1.1.1.1">Cloudflare · one.one.one.one (1.1.1.1)</option>
                <option value="8.8.8.8">Google · dns.google (8.8.8.8)</option>
              </select>
            </label>
            <small>When enabled, a separate check sends the first approved hostname to your
              gateway ({panel.gateway}) and public resolver ({panel.resolver}) over UDP and TCP
              port 53. It also checks HTTPS at the selected address without a DNS lookup.
              Checks follow the external interval with a 60-second minimum and independent retry delays.
              Enable only if your gateway provides DNS.</small>
          </>}
        </>}
        {tab === "Integrations" && <Integrations catalog={panel.integrations} data={data}
          enabled={Array.isArray(values.integrations) ? values.integrations : []} source={panel.interface} />}
        {tab === "Devices" && (panel.interface ? <>
          {field("discovery", "Allow neighbor discovery")}
          {field("monitoring", "Check selected devices")}
          {field("mdns", "Allow multicast DNS hints")}
          {field("arp_targets", "Approved ARP addresses within the authorized subnet, comma separated")}
          <small>Active checks require discovery and an inventory interval of at least 60 seconds.</small>
        </> : <p>Simulated inventory. Live discovery is unavailable in fixture mode.</p>)}
        {tab === "Notifications" && <>
          {field("device_alerts_enabled", "Allow device alerts")}
          {field("service_alerts_enabled", "Allow service alerts")}
          <p>Enable alerts in each dashboard section for this tab. Keep the tab open. Host update notifications are configured separately.</p>
          <button type="button" onClick={notify}>Test desktop notification</button>
          <small role="status">{test}</small>
        </>}
        {tab === "Investigations" && <>
          <label>Provider<select name="agent_provider" value={String(selected)} onChange={e => choose(e.target.value)}>
            <option value="disabled">Disabled</option><option value="fake">Local simulation</option>
            {panel.interface && <option value="ollama">Ollama · Local network</option>}
            {panel.interface && <option value="muse">Muse Inference · Local network</option>}
            {panel.interface && <option value="openai">OpenAI · Cloud</option>}
          </select></label>
          {selected === "openai" && field("agent_model", "Model ID (blank uses the worker default)")}
          {selected === "ollama" && <fieldset className="local-model">
            <legend>Local Ollama server</legend>
            <label>Laptop IPv4 address
              <input name="ollama_host" required maxLength={15} inputMode="decimal"
                placeholder="192.168.1.50" defaultValue={String(values.ollama_host)} />
            </label>
            <label>Installed model
              <input name="ollama_model" required maxLength={80} placeholder="qwen3:8b"
                defaultValue={String(values.ollama_model)} />
            </label>
            <small>Use the laptop’s address on the approved subnet. Guardian connects over unencrypted HTTP on port 11434. Restrict access to the Pi.</small>
            <small>Start Ollama with OLLAMA_NO_CLOUD=1. Guardian checks local-only mode before sending evidence. There is no cloud fallback.</small>
            <label><input name="ollama" type="checkbox" /> I authorize sending minimized evidence to this laptop via {panel.interface}.</label>
          </fieldset>}
          {selected === "muse" && <fieldset className="local-model">
            <legend>Muse Inference server</legend>
            <label>Laptop IPv4 address
              <input name="muse_host" required maxLength={15} inputMode="decimal"
                placeholder="192.168.1.50" defaultValue={String(values.muse_host)} />
            </label>
            <label>Model ID from Muse Inference
              <input name="muse_model" required maxLength={80} placeholder="glimmer_1_5"
                defaultValue={String(values.muse_model)} />
            </label>
            <small>Muse Glimmer runs locally with muse-inference. Guardian uses its HTTP API on port 8000 and does not send evidence to a cloud provider. Restrict access to the Pi.</small>
            <small>Guardian requests JSON output, but Muse does not enforce Guardian’s schema; every response is still validated and tool calls are policy-checked locally.</small>
            <label><input name="muse" type="checkbox" /> I authorize sending minimized evidence to this laptop via {panel.interface}.</label>
          </fieldset>}
          {field("agent_auto", "Queue investigations automatically")}
          {field("agent_active_probes", "Allow bounded diagnostic probes")}
          <div className="numbers">
            {field("agent_max_calls", "Tool calls", 1, 8)}
            {field("agent_seconds", "Run budget (s)", 0.1, 60)}
            {field("agent_token_limit", "Token budget", 1, 100000)}
          </div>
          {selected === "openai" && <label><input name="cloud" type="checkbox" /> I authorize sending minimized evidence to OpenAI for cloud investigations. Charges may apply. A worker API key is required.</label>}
        </>}
        {tab === "Storage" && <>
          <p>{bytes(panel.used_bytes)} database · {bytes(panel.free_bytes)} free on local disk</p>
          <p>Most recent host snapshot · {deployment?.last_backup ? stamp(deployment.last_backup) : "Unavailable"}</p>
          <div className="numbers">
            {field("raw_days", "Raw history (days)", 1, 3650)}
            {field("hourly_days", "Hourly history (days)", 1, 3650)}
            {field("incident_days", "Incidents and audit (days)", 1, 3650)}
          </div>
          <label><input type="checkbox" name="expiry" /> I accept deletion of older history if I shorten retention.</label>
        </>}
        {panel.interface && ["Devices","Monitoring","Investigations"].includes(tab) &&
          <label><input type="checkbox" name="network" /> I authorize the selected network checks on {panel.interface}.</label>}
        {!(tab === "Devices" && !panel.interface) && <>
          {sensitive && <label>Confirm administrator password<input name="password" type="password" autoComplete="current-password" required /></label>}
          <button className="primary" disabled={busy}>Save {tab.toLowerCase()}</button>
        </>}
      </form>}
      <p role="status">{message}</p>
    </div>
  </div>;
}

export function Administration({ data, refresh, close, signOut }: SettingsProps & { signOut: () => void }) {
  const [error, report] = useState("");
  return <Modal title="Settings" close={close} className="administration" actions={
    <button onClick={async () => {
      try { await send("logout", {}); signOut(); }
      catch { report("Sign out failed. Please retry."); }
    }}>Sign out</button>
  }>
    {error && <p role="alert">{error}</p>}
    <Preferences data={data} refresh={refresh} close={close} />
  </Modal>;
}
