export type AuditedTool = {
  tool: string;
  decision: string;
  arguments: unknown;
  duration_ms: number | null;
  error_code: string | null;
  result: Record<string, unknown>[];
};

export const questions = {
  failures: "Which checks failed?",
  dns: "Did DNS lookups succeed?",
  latency: "How long did HTTPS checks take?",
};

// Use just the last successful read so repeated tool calls don't double-count samples.
export function answer(tools: AuditedTool[], question: keyof typeof questions) {
  const history = [...tools].reverse().find(t => t.tool === "get_probe_history" &&
    t.decision === "allowed" && t.error_code === null && t.duration_ms != null);
  const rows = (history?.result ?? []).filter(r =>
    typeof r.id === "string" && /^tool-\d+-\d+$/.test(r.id) &&
    ["gateway", "dns", "https"].includes(String(r.kind)) &&
    ["ok", "error", "skipped"].includes(String(r.status)));
  const missing = "This run has too little saved evidence to answer.";
  if (!rows.length) return missing;
  if (question === "latency") {
    const timed = rows.filter(r => r.kind === "https" && r.status === "ok" &&
      typeof r.latency_ms === "number" && Number.isFinite(r.latency_ms) && r.latency_ms >= 0);
    if (!timed.length) return missing;
    const slowest = timed.reduce((a, b) => Number(a.latency_ms) >= Number(b.latency_ms) ? a : b);
    return `The longest of ${timed.length} timed HTTPS checks took ${slowest.latency_ms} ms (${slowest.id}). This measures response time only. It cannot establish download speed.`;
  }
  const samples = question === "dns" ? rows.filter(r => r.kind === "dns") : rows;
  const attempted = samples.filter(r => r.status !== "skipped");
  if (!attempted.length) return missing;
  const failed = attempted.filter(r => r.status === "error");
  const examples = (failed.length ? failed : attempted).slice(0, 3)
    .map(r => `${r.kind === "gateway" ? "Gateway" : String(r.kind).toUpperCase()} (${r.id})`);
  const count = question === "dns"
    ? `${attempted.length - failed.length} of ${attempted.length} DNS lookups succeeded.`
    : `${failed.length} of ${attempted.length} attempted checks failed.`;
  return `${count} ${failed.length ? "Errors" : "Replies"} include ${examples.join(", ")}. These samples alone cannot establish an outage.`;
}
