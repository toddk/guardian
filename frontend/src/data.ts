export type Probe = {
  id: number;
  timestamp: string;
  target: string;
  probe_type: string;
  latency_ms: number | null;
  vantage: string;
  resolver: string | null;
  status: string;
  error_code: string | null;
};
type LatestProbe = Probe & {
  baseline_samples: number;
  baseline_required: number;
  median_ms: number | null;
  p95_ms: number | null;
};
export type Overview = {
  mode: "fixture" | "live";
  device_count: number;
  open_incidents: number;
  incident_count: number;
  probes: LatestProbe[];
  collectors: {
    job: string;
    completed_at: string | null;
    status: string;
    stale: boolean;
  }[];
};
export type Device = {
  id: number;
  display_name: string;
  ip: string;
  mac: string;
  interface: string;
  last_seen: string;
  trust_status: string;
};

export function summary(data: Overview) {
  if (data.collectors.some((c) => c.status === "error"))
    return "Collector error";
  if (data.collectors.some((c) => c.status === "waiting"))
    return "Waiting for samples";
  if (data.collectors.some((c) => c.stale)) return "Collection delayed";
  if (!data.probes.length) return "Waiting for probes";
  if (data.probes.some((p) => p.status !== "ok")) return "Check probe results";
  if (data.open_incidents > 0) return "Review open incidents";
  return "All probes responding";
}

export function series(samples: Probe[], selected: Probe) {
  return samples
    .filter(
      (p) =>
        p.target === selected.target &&
        p.probe_type === selected.probe_type &&
        p.vantage === selected.vantage &&
        p.resolver === selected.resolver,
    )
    .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
}

export const stamp = (date: string) =>
  new Date(date).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });

export async function read<T>(path: string): Promise<T> {
  const r = await fetch("/api/v1/" + path, {
    signal: AbortSignal.timeout(6000),
    cache: "no-store",
  });
  if (!r.ok) throw Error();
  return r.json();
}

export function baseline(probe: LatestProbe) {
  if (probe.median_ms == null || probe.p95_ms == null) {
    return `Insufficient evidence for a latency baseline · ${probe.baseline_samples} of ${probe.baseline_required} successful checks`;
  }
  return `Median ${probe.median_ms} ms · 95th percentile ${probe.p95_ms} ms · ${probe.baseline_samples} checks`;
}

export function investigationPending(status: string) {
  return ["queued", "running", "deferred"].includes(status);
}

export function investigationHeaders(protocol: string, token: string, key: string) {
  // On the LAN, the browser uses Authorization for the HTTPS proxy login.
  const name = protocol === "https:" ? "X-Guardian-Authorization" : "Authorization";
  return { [name]: "Bearer " + token, "Idempotency-Key": key };
}
