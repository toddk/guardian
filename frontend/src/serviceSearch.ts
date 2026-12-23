export type LinkedDevice = {
  id: number;
  display_name: string;
  label: string;
  category: string;
  hostname: string | null;
  mac: string;
  ip: string | null;
};

type Searchable = {
  name: string;
  website: string;
  provider: string;
  status_host: string;
  devices: number[];
  linked_devices: LinkedDevice[];
  latest: { source: string; status: string }[];
};

export const clearFilters = { query: "", links: "", check: "" };

export function matchesService(s: Searchable, filters: typeof clearFilters) {
  if (filters.links === "linked" && !s.devices.length) return false;
  if (filters.links === "unlinked" && s.devices.length) return false;
  if (filters.check === "reported" && !s.latest.some(c => c.source !== "website" &&
    ["degraded", "partial_outage", "major_outage", "maintenance"].includes(c.status))) return false;
  if (filters.check === "failed" && !s.latest.some(c => c.source === "website" && c.status === "failed")) return false;
  if (filters.check === "pending" && s.latest.length >= Number(!!s.website) + Number(!!s.status_host)
    && !s.latest.some(c => ["unknown", "stale"].includes(c.status))) return false;

  const q = filters.query.trim().toLowerCase();
  if (!q) return true;
  const includes = (value: string | null) => value?.toLowerCase().includes(q);
  if ([s.name, s.website, s.status_host, s.status_host && s.provider].some(includes)) return true;
  const mac = q.replace(/[:.-]/g, "");
  return s.linked_devices.some(d =>
    [d.display_name, d.label, d.category, d.hostname, d.mac, d.ip].some(includes) ||
    q === "#" + d.id || (/^[a-f0-9]{4,12}$/.test(mac) && d.mac.replaceAll(":", "").toLowerCase().includes(mac))
  );
}
