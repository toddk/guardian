import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  series,
  summary,
  type Probe,
  type Overview,
  type Device,
} from "./data.ts";
import "./style.css";

const stamp = (date: string) =>
  new Date(date).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
const clock = (date: string) => new Date(date).toLocaleTimeString();
const key = (probe: Probe) => probe.probe_type + "/" + probe.target;
const order = ["gateway", "dns", "https"];
const pageSize = 20;

async function read<T>(path: string): Promise<T> {
  const r = await fetch("/api/v1/" + path, {
    signal: AbortSignal.timeout(6000),
    cache: "no-store",
  });
  if (!r.ok) throw Error();
  return r.json();
}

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
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState("");
  const [snapshot, setSnapshot] = useState<{
    data: Overview;
    devices: Device[];
    samples: Probe[];
  }>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: number;
    async function update() {
      try {
        const [data, devices, samples] = await Promise.all([
          read<Overview>("overview"),
          read<Device[]>(
            "devices?limit=" + pageSize + "&offset=" + page * pageSize,
          ),
          read<Probe[]>("metrics"),
        ]);
        if (active) {
          setSnapshot({ data, devices, samples });
          setFailed(false);
        }
      } catch {
        if (active) setFailed(true);
      }
      if (active) timer = window.setTimeout(update, 5000);
    }
    update();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [page]);
  if (!snapshot)
    return (
      <main>
        Guardian ·{" "}
        {failed ? "API unavailable. Retrying…" : "Loading observations…"}
      </main>
    );
  const { data, devices, samples } = snapshot;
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
            Guardian
          </strong>
          <b>
            {data.mode === "fixture" ? "Fixture data · simulated" : "Live data"}
          </b>
        </div>
      </header>
      <main>
        <div className="row">
          <h1>Network overview</h1>
          <span className="state" role="status">
            {failed ? "API unavailable · showing saved data" : summary(data)}
          </span>
        </div>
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
                <History points={series(samples, current)} />
              </>
            )}
          </section>
        </div>
        <section>
          <div className="row">
            <h2>
              Device inventory <em>{data.device_count}</em>
            </h2>
            <small>Last seen in local time</small>
          </div>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {[
                    "Device",
                    "IPv4",
                    "MAC address",
                    "Interface",
                    "Trust",
                    "Last seen",
                  ].map((s) => (
                    <th key={s}>{s}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {devices.map((d) => (
                  <tr key={d.id}>
                    <td>{d.display_name}</td>
                    <td>{d.ip}</td>
                    <td>{d.mac}</td>
                    <td>{d.interface}</td>
                    <td>{d.trust_status}</td>
                    <td>{stamp(d.last_seen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!devices.length && <p>No devices observed.</p>}
          {data.device_count > pageSize && (
            <div className="row">
              <button disabled={!page} onClick={() => setPage(page - 1)}>
                Previous
              </button>
              <button
                disabled={(page + 1) * pageSize >= data.device_count}
                onClick={() => setPage(page + 1)}
              >
                Next
              </button>
            </div>
          )}
        </section>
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
