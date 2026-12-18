import test from "node:test";
import assert from "node:assert/strict";
import { series, summary } from "../src/data.ts";

const a = {
  target: "host",
  probe_type: "dns",
  status: "ok",
  timestamp: "2026-01-01T01:00:00Z",
};
test("history separates targets and protocols, preserving gaps", () => {
  const b = { ...a, timestamp: "2026-01-01T00:00:00Z", latency_ms: null };
  assert.deepEqual(
    series([a, { ...a, target: "other" }, b, { ...a, probe_type: "https" }], a),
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
