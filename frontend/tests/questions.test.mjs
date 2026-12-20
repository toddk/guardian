import test from "node:test";
import assert from "node:assert/strict";
import { answer } from "../src/questions.ts";

const history = {
  tool: "get_probe_history", decision: "allowed", error_code: null, duration_ms: 0,
  result: [
    { kind: "dns", id: "tool-1-1", status: "error" },
    { kind: "https", id: "tool-1-2", status: "skipped" },
    { kind: "dns", id: "tool-1-3", status: "ok" },
    { kind: "https", id: "tool-1-4", status: "ok", latency_ms: 57 },
  ],
};

test("answers cite a single audited history and distinguish skips from failures", () => {
  assert.match(answer([history, history], "failures"), /1 of 3 .*DNS \(tool-1-1\)/);
  assert.match(answer([history], "dns"), /1 of 2 DNS lookups succeeded/);
  assert.match(answer([history], "latency"), /57 ms \(tool-1-4\)/);
});

test("denied, unfinished, unrelated and insufficient records cannot support an answer", () => {
  for (const change of [{ decision: "denied" }, { error_code: "cancelled" },
    { duration_ms: null }, { tool: "record_findings" }, { result: [] },
    { result: [{ kind: "https", status: "ok", id: "untrusted", latency_ms: 1 }] }]) {
    assert.match(answer([{ ...history, ...change }], "latency"), /too little/);
  }
});
