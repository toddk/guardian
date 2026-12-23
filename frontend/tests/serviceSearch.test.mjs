import test from "node:test";
import assert from "node:assert/strict";
import { clearFilters, matchesService } from "../src/serviceSearch.ts";

const service = {
  name: "Studio Stream", website: "video.example", provider: "rss", status_host: "status.example",
  devices: [12], linked_devices: [{
    id: 12, display_name: "Bike", hostname: "trainer.local", category: "Fitness",
    label: "Garage", ip: "192.0.2.42", mac: "02:00:00:00:00:ab",
  }],
  latest: [{ source: "website", status: "reachable" }, { source: "rss", status: "maintenance" }],
};
const matches = (filters, row = service) => matchesService(row, { ...clearFilters, ...filters });

test("service and linked device search accepts mixed case, normalized MACs and exact IDs", () => {
  for (const query of [" studio ", "video.", "status.", "RSS", "BIKE", "trainer", "Fitness", "garage",
    "192.0.2.42", "0200000000ab", "02-00-00-00-00-AB", "#12"]) {
    assert.ok(matches({ query, links: "linked" }), query);
  }
  for (const query of ["#1", "192.0.2.11", "unrelated"]) assert.ok(!matches({ query }));
  assert.ok(!matches({ links: "unlinked" }));
});

test("standalone website does not match inactive provider or missing device fields", () => {
  const row = { ...service, status_host: "", devices: [], linked_devices: [], latest: [service.latest[0]] };
  assert.ok(matches({ links: "unlinked", query: "video" }, row));
  assert.ok(!matches({ query: "rss" }, row));
  assert.ok(!matches({ check: "pending" }, row));
  assert.ok(!matches({ links: "linked" }, row));
});

test("check filters distinguish published disruptions, failed websites and incomplete evidence", () => {
  assert.ok(matches({ check: "reported", links: "linked", query: "bike" }));
  assert.ok(!matches({ check: "failed" }));
  const failed = { ...service, latest: [{ source: "website", status: "failed" }] };
  assert.ok(matches({ check: "failed" }, failed));
  assert.ok(!matches({ check: "reported" }, failed));
  assert.ok(matches({ check: "pending" }, failed));
  for (const status of ["unknown", "stale"]) {
    assert.ok(matches({ check: "pending" }, { ...service, latest: [service.latest[0], { source: "rss", status }] }));
  }
});
