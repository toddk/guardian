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
  integrations: {
    key: string;
    state: "waiting" | "ready" | "stale" | "unavailable" | "timeout" | "invalid_data";
    attempted: string | null;
    completed: string | null;
    interval: number | null;
    values: Record<string, number>;
    changes: Record<string, number>;
  }[];
  restriction: { signal: boolean | null; summary: string; checks: Probe[] } | null;
  enrolled: boolean;
  signed_in: boolean;
  appliance: string;
  timezone: string;
  clock_24h: boolean;
  device_alerts_enabled: boolean;
  service_alerts_enabled: boolean;
  version: string;
  build: number | null;
  mode: "fixture" | "live";
  discovery: boolean;
  mdns: boolean;
  arp_target_count: number;
  monitoring: boolean;
  device_edits: boolean;
  device_alerts: number[];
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
  label: string;
  category: string;
  service_ids: number[];
  first_seen: string;
  vendor_hint: string | null;
  ip: string;
  mac: string;
  interface: string;
  last_seen: string;
  trust_status: string;
  hostname: string | null;
  checked_at: string | null;
  check_status: string | null;
  check_reason: string | null;
  monitored: boolean;
  alert: boolean;
};

export type InventoryPage = {
  items: Device[];
  address_query: string | null;
  total: number;
  categories: string[];
  services: { id: number; name: string }[];
};

export function buildLabel({ version, build }: Pick<Overview, "version" | "build">) {
  if (!version) return "";
  return `v${version} · ${build == null ? "Local build" : `Build #${build}`}`;
}

export function summary(data: Overview) {
  if (data.collectors.some((c) => c.status === "error"))
    return "Collector error";
  if (data.collectors.some((c) => c.status === "waiting"))
    return "Waiting for samples";
  if (data.collectors.some((c) => c.stale)) return "Collection delayed";
  if (!data.probes.length) return "Waiting for probes";
  if (data.restriction?.signal) return "Review DNS comparison";
  if (data.probes.some((p) => p.status !== "ok")) return "Check probe results";
  if (data.open_incidents > 0) return "Review open incidents";
  if (data.restriction?.checks.some(c => c.status !== "ok")) return "Review DNS comparison";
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

let display: Intl.DateTimeFormatOptions = {};
export function configureDisplay(data: Pick<Overview, "timezone" | "clock_24h">) {
  display = data.clock_24h ? { hourCycle: "h23" } : {};
  if (data.timezone) {
    try {
      new Intl.DateTimeFormat(undefined, { timeZone: data.timezone });
      display.timeZone = data.timezone;
    } catch { /* Use browser time when this browser lacks the selected zone. */ }
  }
}
export const clock = (date: string) => new Date(date).toLocaleTimeString(undefined, display);
export const stamp = (date: string) =>
  new Date(date).toLocaleString(undefined, {
    ...display,
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });

export class SessionExpired extends Error {}

export async function read<T>(path: string): Promise<T> {
  const r = await fetch("/api/v1/" + path, {
    signal: AbortSignal.timeout(6000),
    cache: "no-store",
  });
  if (r.status === 401) throw new SessionExpired();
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

export function serviceAssessment(readings: {source: string; status: string}[], data: Overview) {
  const website = readings.find(r => r.source === "website");
  const report = readings.find(r => r.source !== "website");
  const healthy = !data.restriction?.signal && ["gateway", "external"].every(job => data.collectors.some(c =>
    c.job === job && !c.stale && c.status === "ok")) &&
    ["gateway", "dns", "https"].every(kind => data.probes.some(p => p.probe_type === kind)) &&
    data.probes.every(p => p.status === "ok");
  if (report && ["degraded", "partial_outage", "major_outage"].includes(report.status)) {
    return healthy
      ? "A disruption is reported. Current network checks look healthy. Check the affected features before troubleshooting at home."
      : "A disruption is reported. A local issue is also possible. Review the latest network checks.";
  }
  if (report?.status === "maintenance") return "Maintenance reported. Check which features are affected.";
  if (website?.status === "failed") return healthy
    ? "Website check failed while other checks look healthy. The cause is unconfirmed."
    : "Website check failed. Check local connectivity before drawing conclusions.";
  if (readings.some(r => r.status === "stale")) return "Checks delayed. Current service health is uncertain.";
  if (report?.status === "unknown") return "No confirmed provider status.";
  return "";
}

export function managementHeaders(): Record<string, string> {
  return { "X-Guardian-Action": "dashboard" };
}

export function investigationHeaders(key: string) {
  return { ...managementHeaders(), "Idempotency-Key": key };
}

export function availability(d: Device, data: Overview) {
  if (!d.monitored) return "Unmonitored";
  if (!data.monitoring) return "Paused";
  const inventory = data.collectors.find(c => c.job === "inventory");
  if (!inventory || inventory.stale || inventory.status === "error") return "Check delayed";
  if (d.alert) return "Missed replies";
  if (!d.checked_at) return "Pending";
  if (d.check_status === "ok") return "Replied";
  if (d.check_status === "timeout") return "No reply";
  return "Unconfirmed";
}

export function evidenceStatus(s: { status: string; latency_ms?: number; error_code?: string }) {
  if (s.status === "missing") return "Unknown";
  if (s.status === "skipped" && s.error_code === "dns_failed") return "Skipped · DNS failed";
  if (s.status === "unknown") return "Inconclusive" + (s.error_code ? " · " + s.error_code.replaceAll("_", " ") : "");
  if (s.status === "ok" && s.latency_ms != null) return s.latency_ms + " ms";
  if (s.error_code?.startsWith("ede_")) return "DNS policy · " + s.error_code.slice(4);
  if (s.error_code === "dns_refused") return "DNS request refused";
  if (s.error_code === "refused") return "Connection refused";
  return s.error_code ?? s.status;
}
