export type Probe = {
  id: number;
  timestamp: string;
  target: string;
  probe_type: string;
  latency_ms: number | null;
  status: string;
  error_code: string | null;
};
export type Overview = {
  mode: "fixture" | "live";
  device_count: number;
  probes: Probe[];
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
  return "All probes responding";
}

export function series(samples: Probe[], selected: Probe) {
  return samples
    .filter(
      (p) =>
        p.target === selected.target && p.probe_type === selected.probe_type,
    )
    .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
}
