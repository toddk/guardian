import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  SessionExpired,
  baseline,
  buildLabel,
  read,
  series,
  summary,
  type Probe,
  type Overview,
} from "./data.ts";
import { Inventory } from "./Inventory.tsx";
import { Services } from "./Services.tsx";
import { Administration, Credentials, type Access } from "./Administration.tsx";
import { clock, configureDisplay } from "./data.ts";
import { Assistant } from "./Assistant.tsx";
import { HealthHistory } from "./HealthHistory.tsx";
import { Restrictions } from "./Restrictions.tsx";
import { Incidents } from "./Incidents.tsx";
import "./style.css";

const key = (probe: Probe) => probe.probe_type + "/" + probe.target;
const order = ["gateway", "dns", "https"];

function History({ points }: { points: Probe[] }) {
  if (!points.length) return <p>No samples in the last hour.</p>;
  const max = Math.max(
    5,
    Math.ceil(Math.max(...points.map((p) => p.latency_ms ?? 0)) / 5) * 5,
  );
  const start = Date.parse(points[0].timestamp);
  const end = Date.parse(points[points.length - 1].timestamp);
  const x = (p: Probe) =>
    end === start
      ? 310
      : 10 + (600 * (Date.parse(p.timestamp) - start)) / (end - start);
  const y = (p: Probe) => 154 - (140 * (p.latency_ms ?? 0)) / max;
  return (
    <>
      <div className="chart">
        <div className="axis">
          <span>{max} ms</span>
          <span>{max / 2}</span>
          <span>0</span>
        </div>
        <svg
          viewBox="0 0 620 170"
          role="img"
          aria-label="Latency in milliseconds over time"
        >
          {[14, 84, 154].map((n) => (
            <line
              key={n}
              x1="0"
              x2="620"
              y1={n}
              y2={n}
              stroke="#d7dfdf"
              strokeDasharray="5 5"
            />
          ))}
          {points.map((p, i) => {
            const prev = points[i - 1];
            return (
              <g key={p.id}>
                {prev && prev.latency_ms !== null && p.latency_ms !== null && (
                  <line
                    x1={x(prev)}
                    y1={y(prev)}
                    x2={x(p)}
                    y2={y(p)}
                    stroke="#047a72"
                    strokeWidth="3"
                  />
                )}
                <circle
                  cx={x(p)}
                  cy={y(p)}
                  r={points.length > 40 ? 2 : 5}
                  fill={p.latency_ms === null ? "#b45414" : "#047a72"}
                >
                  <title>
                    {clock(p.timestamp)} ·{" "}
                    {p.latency_ms === null
                      ? p.error_code
                      : p.latency_ms + " ms"}
                  </title>
                </circle>
              </g>
            );
          })}
        </svg>
      </div>
      <div className="row ticks">
        <span>{clock(points[0].timestamp)}</span>
        <span>{points.length} samples</span>
        <span>{clock(points[points.length - 1].timestamp)}</span>
      </div>
      {points.some((p) => p.latency_ms === null) && (
        <small>Orange dots indicate failed or skipped checks.</small>
      )}
    </>
  );
}

function App() {
  const [access, setAccess] = useState<Access>();
  const [retry, setRetry] = useState(0);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    read<Access>("admin/session").then(status => {
      if (active) setAccess(status);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [retry]);
  function check() {
    setAccess(undefined);
    setFailed(false);
    setRetry(n => n+1);
  }
  if (access?.signed_in) return <Dashboard lock={check} />;
  return <main className="login">
    <section className="administration">
      <h1>Guardian</h1>
      {access ? <Credentials data={access} refresh={check} /> :
        failed ? <><p role="alert">Could not reach Guardian.</p><button onClick={check}>Retry</button></> :
        <p role="status">Checking session…</p>}
    </section>
  </main>;
}

function Dashboard({ lock }: { lock: () => void }) {
  const [assistant, ask] = useState(false);
  const [thread, newThread] = useState(() => {
    try {
      const saved = sessionStorage.getItem("guardian.thread");
      if (saved) return saved;
    } catch { /* Session storage may be disabled. */ }
    return crypto.randomUUID?.() ?? "";
  });
  useEffect(() => {
    if (thread) {
      try { sessionStorage.setItem("guardian.thread", thread); }
      catch { /* The conversation remains available until reload. */ }
    }
  }, [thread]);
  const [health, showHealth] = useState(false);
  const [serviceTarget, viewService] = useState<{ id: number }>();
  const [settings, open] = useState(false);
  const [revision, refresh] = useState(0);
  const [selected, setSelected] = useState("");
  const [snapshot, setSnapshot] = useState<{
    data: Overview;
    samples: Probe[];
  }>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: number;
    async function update() {
      try {
        const [data, samples] = await Promise.all([
          read<Overview>("overview"),
          read<Probe[]>("metrics"),
        ]);
        if (active) {
          configureDisplay(data);
          setSnapshot({ data, samples });
          setFailed(false);
        }
      } catch (error) {
        if (active && error instanceof SessionExpired) { lock(); return; }
        if (active) setFailed(true);
      }
      if (active) timer = window.setTimeout(update, 5000);
    }
    update();
    const restore = (event: PageTransitionEvent) => { if (event.persisted) lock(); };
    window.addEventListener("pageshow", restore);
    return () => {
      window.removeEventListener("pageshow", restore);
      active = false;
      clearTimeout(timer);
    };
  }, [revision]);
  if (!snapshot)
    return (
      <main>
        Guardian ·{" "}
        {failed ? "API unavailable. Retrying…" : "Loading observations…"}
      </main>
    );
  const { data, samples } = snapshot;
  const probes = [...data.probes].sort(
    (a, b) =>
      order.indexOf(a.probe_type) - order.indexOf(b.probe_type) ||
      a.target.localeCompare(b.target),
  );
  const current = probes.find((p) => key(p) === selected) ?? probes[0];
  return (
    <>
      <header>
        <div className="row">
          <strong>
            <svg width="29" height="32" viewBox="0 0 29 32" aria-hidden="true">
              <path fill="#72e0bf" d="M14 1 27 6v9q0 10-13 16Q1 25 1 15V6Z" />
              <path
                stroke="#102c35"
                strokeWidth="2.5"
                fill="none"
                d="M4 16h6l3-7 4 13 3-6h5"
              />
            </svg>
            <span>
              {data.appliance || "Guardian"}{" "}
              <small>{buildLabel(data)}</small>
            </span>
          </strong>
          <b>
            {data.mode === "fixture" ? "Fixture data · simulated" : "Live data"}
          </b>
          <button aria-haspopup="dialog" onClick={() => open(true)}>
            Settings
          </button>
        </div>
      </header>
      <main>
        {settings && <Administration data={data} refresh={() => refresh(n => n+1)}
          close={() => open(false)} signOut={lock} />}
        <div className="row">
          <div className="row">
            <h1>Network overview</h1>
            <button aria-haspopup="dialog" onClick={() => showHealth(true)}>Health history</button>
            <button className="ask" aria-haspopup="dialog" disabled={!thread} onClick={() => ask(true)}>Ask Guardian</button>
          </div>
          <span className="state" role="status">
            {failed ? "API unavailable · showing saved data" : summary(data)}
          </span>
        </div>
        {assistant && <Assistant thread={thread} reset={() => newThread(crypto.randomUUID())}
          close={() => ask(false)} settings={() => { ask(false); open(true); }} />}
        {health && <HealthHistory close={() => showHealth(false)} />}
        <div className="grid">
          <section>
            <h2>Latest probes</h2>
            {probes.map((p) => (
              <button
                className="probe row"
                key={key(p)}
                onClick={() => setSelected(key(p))}
                aria-pressed={key(p) === key(current)}
              >
                <span>
                  <strong>{p.probe_type.toUpperCase()}</strong>
                  <small>{p.target}</small>
                </span>
                <span className={p.status}>
                  {p.latency_ms === null ? p.error_code : p.latency_ms + " ms"}
                </span>
              </button>
            ))}
            {!current && <p>Waiting for worker…</p>}
          </section>
          <section>
            <div className="row">
              <h2>Latency history</h2>
              <small>Last hour · latest 200 checks</small>
            </div>
            {current && (
              <>
                <p>
                  {current.probe_type.toUpperCase()} · {current.target}
                </p>
                <small>{baseline(current)}</small>
                <History points={series(samples, current)} />
              </>
            )}
          </section>
        </div>
        <Restrictions data={data} />
        <Services data={data} target={serviceTarget} refresh={() => refresh(n => n + 1)} />
        <Incidents data={data} />
        <Inventory data={data} viewService={id => viewService({ id })} refresh={() => refresh(n => n + 1)} />
        <footer>
          <strong>Collectors</strong>
          {data.collectors.map((c) => (
            <span key={c.job}>
              {c.job} · {c.completed_at ? clock(c.completed_at) : "pending"} ·{" "}
              {c.stale ? "stale" : c.status}
            </span>
          ))}
        </footer>
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
