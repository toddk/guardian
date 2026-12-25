import test from "node:test";
import assert from "node:assert/strict";
import { serviceAssessment } from "../src/data.ts";
import { clock, configureDisplay } from "../src/data.ts";

test("session edits use the dashboard header without a bearer token", () => {
  assert.deepEqual(managementHeaders(), { "X-Guardian-Action": "dashboard" });
  assert.deepEqual(investigationHeaders("uuid"),
    { "X-Guardian-Action": "dashboard", "Idempotency-Key": "uuid" });
});

test("appliance time preferences only affect display", () => {
  configureDisplay({ timezone: "UTC", clock_24h: true });
  assert.match(clock("2026-12-20T14:38:00Z"), /14:38/);
  configureDisplay({ timezone: "", clock_24h: false });
});

test("service disruptions and local health remain independent", () => {
  const data = {
    collectors: ["gateway", "external"].map(job => ({ job, stale: false, status: "ok" })),
    probes: ["gateway", "dns", "https"].map(probe_type => ({ probe_type, status: "ok" })),
  };
  const status = [{ source: "website", status: "reachable" },
    { source: "statuspage", status: "partial_outage" }];
  assert.match(serviceAssessment(status, data), /network checks look healthy/);
  data.collectors[0].stale = true;
  assert.match(serviceAssessment(status, data), /local issue is also possible/);
  status[1].status = "unknown";
  assert.match(serviceAssessment(status, data), /No confirmed/);
  status[1].status = "stale";
  assert.match(serviceAssessment(status, data), /uncertain/);
});
import { availability, buildLabel, evidenceStatus, managementHeaders, baseline, series, summary, investigationHeaders, investigationPending } from "../src/data.ts";

test("header follows the API build across deployments and older releases", () => {
  assert.equal(buildLabel({ version: "0.1.0", build: 68 }), "v0.1.0 · Build #68");
  assert.equal(buildLabel({ version: "0.1.0", build: null }), "v0.1.0 · Local build");
  assert.equal(buildLabel({}), "");
});

const a = {
  target: "host",
  probe_type: "dns",
  status: "ok",
  timestamp: "2026-01-01T01:00:00Z",
};
test("history separates targets and protocols, preserving gaps", () => {
  const b = { ...a, timestamp: "2026-01-01T00:00:00Z", latency_ms: null };
  assert.deepEqual(
    series([
        a, { ...a, target: "other" }, b, { ...a, probe_type: "https" },
        { ...a, vantage: "other" }, { ...a, resolver: "other" },
      ], a),
    [b, a],
  );
});
test("stale readings and missing samples cannot show healthy", () => {
  assert.equal(
    summary({ collectors: [{ stale: true }], probes: [a] }),
    "Collection delayed",
  );
  assert.equal(summary({ collectors: [], probes: [] }), "Waiting for probes");
  assert.equal(
    summary({ collectors: [], probes: [{ ...a, status: "error" }] }),
    "Check probe results",
  );
  assert.equal(
    summary({ collectors: [], probes: [a] }),
    "All probes responding",
  );
});

test("active incident remains visible during recovery", () => {
  assert.equal(summary({ collectors: [], probes: [a], open_incidents: 1 }),
    "Review open incidents");
});

test("baseline explains missing evidence and handles zero latency", () => {
  assert.match(baseline({baseline_samples: 2, baseline_required: 20}),
    /Insufficient evidence.*2 of 20/);
  assert.match(baseline({baseline_samples: 20, median_ms: 0, p95_ms: 5}),
    /Median 0 ms.*95th percentile 5 ms/);
});

test("pending investigations cannot be resubmitted during backoff", () => {
  for (const status of ["queued", "running", "deferred"])
    assert.equal(investigationPending(status), true);
  for (const status of ["failed", "completed", "cancelled"])
    assert.equal(investigationPending(status), false);
});

test("availability keeps the device observation separate from the last confirmed reply", () => {
  const data = { monitoring: true, collectors: [{ job: "inventory", stale: false, status: "ok" }] };
  const device = { monitored: true, checked_at: "now", check_status: "ok" };
  assert.equal(availability({ ...device, monitored: false }, data), "Unmonitored");
  assert.equal(availability(device, { ...data, monitoring: false }), "Paused");
  assert.equal(availability(device, data), "Replied");
  assert.equal(availability({ ...device, check_status: "timeout" }, data), "No reply");
  assert.equal(availability({ ...device, alert: true }, data), "Missed replies");
  assert.equal(availability({ ...device, check_status: "unknown" }, data), "Unconfirmed");
  assert.equal(availability(device, { ...data, collectors: [] }), "Check delayed");
});

test("comparison distinguishes missing samples, skipped requests and timeouts", () => {
  assert.equal(evidenceStatus({status: "missing"}), "Unknown");
  assert.equal(evidenceStatus({status: "skipped", error_code: "dns_failed"}), "Skipped · DNS failed");
  assert.equal(evidenceStatus({status: "unknown", error_code: "address_uncertain"}), "Inconclusive · address uncertain");
  assert.equal(evidenceStatus({status: "error", error_code: "timeout"}), "timeout");
  assert.equal(evidenceStatus({status: "ok", latency_ms: 0}), "0 ms");
});

test("DNS comparisons qualify service advice and separate policy from transport errors", () => {
  const data = {
    collectors: ["gateway", "external"].map(job => ({ job, stale: false, status: "ok" })),
    probes: ["gateway", "dns", "https"].map(probe_type => ({ probe_type, status: "ok" })),
    restriction: { signal: true, checks: [] },
  };
  assert.equal(summary(data), "Review DNS comparison");
  assert.match(serviceAssessment([{source: "rss", status: "major_outage"}], data), /local issue/);
  assert.equal(evidenceStatus({status: "error", error_code: "ede_filtered"}), "DNS policy · filtered");
  assert.equal(evidenceStatus({status: "error", error_code: "refused"}), "Connection refused");
  assert.equal(evidenceStatus({status: "error", error_code: "dns_refused"}), "DNS request refused");
});
