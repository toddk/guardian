import { useEffect, useState, type FormEvent } from "react";
import { investigationHeaders, investigationPending, read, stamp } from "./data.ts";
import { answer, questions, type AuditedTool } from "./questions.ts";

const localErrors: Record<string, string> = {
  invalid_arguments: "Ollama returned fields that did not match the requested tool. Guardian blocked the call. Expand the run to see the tool, then start a new investigation.",
  ollama_local_only_required: "Restart Ollama with OLLAMA_NO_CLOUD=1. No evidence was sent on this step.",
  ollama_status_unsupported: "Update Ollama to a version that reports local-only status.",
  ollama_model_missing: "Check the installed model name with ollama list on the laptop.",
  muse_api_unsupported: "Update muse-inference to a version that provides its OpenAI-compatible API.",
  muse_model_missing: "Check the model ID with GET /v1/models on the laptop.",
  provider_unavailable: "Check that the configured local model server is awake and reachable.",
  target_denied: "Check that the laptop address differs from the Pi and gateway.",
  timeout: "The local model exceeded the time budget. Try a smaller model or load it first.",
};

type Attempt = {
  id: number;
  status: string;
  model: string;
  started_at: string;
  error_code: string | null;
};
type History = {
  provider: "disabled" | "fake" | "openai" | "ollama" | "muse";
  manual_enabled: boolean;
  jobs: {
    id: number;
    provider: string;
    incident_id: number;
    compared_at: string | null;
    trigger: string;
    status: string;
    created_at: string;
    next_attempt_at: string;
    attempts: Attempt[];
  }[];
};
type Report = {
  summary: string;
  confidence: string;
  status: string;
  hypotheses: { description: string; supporting: string[]; contradicting: string[] }[];
  limitations: string[];
  recommended_next_steps: string[];
};
type Audit = Attempt & {
  incident_id: number;
  input_tokens: number;
  output_tokens: number;
  context: unknown[];
  outcome: Report | null;
  tools: AuditedTool[];
};

function Findings({ report }: { report: Report }) {
  return (
    <div className="findings">
      <strong>{report.summary}</strong>
      <small>{report.status} · {report.confidence} confidence</small>
      <h4>Hypotheses</h4>
      {report.hypotheses.map((h, i) => (
        <p key={i}>
          {h.description}
          <small>Supporting evidence · {h.supporting.join(", ")}</small>
          <small>Contradicting evidence · {h.contradicting.join(", ") || "None cited"}</small>
        </p>
      ))}
      <h4>Limitations</h4>
      <ul>{report.limitations.map((item, i) => <li key={i}>{item}</li>)}</ul>
      <h4>Suggested checks</h4>
      <ol>{report.recommended_next_steps.map((item, i) => <li key={i}>{item}</li>)}</ol>
    </div>
  );
}

function AuditTrail({ audit }: { audit: Audit }) {
  return (
    <>
      {audit.outcome && <Findings report={audit.outcome} />}
      {audit.tools.some(t => t.tool === "get_probe_history" && t.decision === "allowed") && (
        <div className="findings">
          <strong>Ask about this run</strong>
          <small>Up to 12 checks from the hour before the history lookup. Answers stay in this tab.</small>
          {(Object.keys(questions) as (keyof typeof questions)[]).map(key => (
            <details key={key}>
              <summary>{questions[key]}</summary>
              <p>{answer(audit.tools, key)}</p>
            </details>
          ))}
        </div>
      )}
      <details>
        <summary>Run #{audit.id} · {audit.tools.length} calls · {audit.input_tokens + audit.output_tokens} tokens</summary>
        <h4>Incident evidence</h4>
        <pre>{JSON.stringify(audit.context, null, 2)}</pre>
        {audit.tools.map((tool, i) => (
          <details key={i}>
            <summary>
              {tool.tool} · {tool.decision} · {tool.duration_ms ?? "—"} ms {tool.error_code}
            </summary>
            <pre>{JSON.stringify({ arguments: tool.arguments, result: tool.result }, null, 2)}</pre>
          </details>
        ))}
      </details>
    </>
  );
}

type Subject = { incident: { id: number } } | { device: { id: number }; checkId?: number };

export function Investigations(props: Subject) {
  const forDevice = "device" in props;
  const subject = forDevice ? props.device : props.incident;
  const checkId = forDevice ? props.checkId : undefined;
  const [history, setHistory] = useState<History>();
  const [audit, setAudit] = useState<Audit>();
  const [selected, select] = useState<number>();
  const [offset, setOffset] = useState(0);
  const [reload, refresh] = useState(0);
  const [failed, setFailed] = useState(false);
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState("");
  const path = (forDevice ? "devices/" : "incidents/") + subject.id;
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const result = await read<History>(path + "/investigations?limit=6&offset=" + offset);
        if (!active) return;
        const attempts = result.jobs.slice(0, 5).flatMap(job => job.attempts);
        const id = attempts.find(attempt => attempt.id === selected)?.id ?? attempts[0]?.id;
        const run = id ? await read<Audit>("agent-runs/" + id) : undefined;
        if (active) {
          setHistory(result);
          setAudit(run);
          setFailed(false);
        }
      } catch {
        if (active) setFailed(true);
      }
    }
    load();
    return () => { active = false; };
  }, [subject, path, selected, offset, reload]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    form.reset();
    setMessage("");
    setSending(true);
    try {
      const query = forDevice ? "?check_id=" + checkId : "";
      const response = await fetch("/api/v1/" + path + "/investigate" + query, {
        method: "POST",
        headers: investigationHeaders(crypto.randomUUID()),
        redirect: "error",
        signal: AbortSignal.timeout(8000),
      });
      if (response.ok) {
        select(undefined);
        setOffset(0);
        refresh(n => n + 1);
        setMessage("Investigation requested.");
      } else {
        if (response.status === 429) setMessage("Wait a minute before requesting another run.");
        else if (response.status === 403 && forDevice) setMessage("Update the LAN proxy to allow device reviews.");
        else if (response.status === 404 && forDevice) setMessage("This reading is no longer available. Refresh the local report.");
        else if (response.status === 409) setMessage("An investigation is already active.");
        else setMessage("Request denied. Check the server settings.");
      }
    } catch {
      setMessage("Could not confirm the request. Check the job list before retrying.");
    } finally {
      setSending(false);
    }
  }

  if (!history) return <small>{failed ? "Investigation history unavailable" : "Loading investigations…"}</small>;
  const busy = history.jobs.some(job => investigationPending(job.status));
  return (
    <div className="investigations">
      <div className="row">
        <h3>{forDevice ? "Optional review · Device history" : "Investigations"}</h3>
        <small>{history.provider === "fake" ? "Local simulation" :
          history.provider === "ollama" ? "Ollama · Local network" :
          history.provider === "muse" ? "Muse Inference · Local network" :
          history.provider === "openai" ? "OpenAI · sanitized evidence" : "Disabled"}</small>
      </div>
      {forDevice && history.manual_enabled && checkId && (
        <small>{history.provider === "openai"
          ? "Sends a minimized copy of this comparison to OpenAI. Charges may apply."
          : history.provider === "ollama" ? "Sends minimized evidence to the configured laptop. No cloud fallback."
          : history.provider === "muse" ? "Sends minimized evidence to the configured laptop. No cloud fallback."
          : "Review this comparison with the local simulation."}</small>
      )}
      {history.manual_enabled && offset === 0 && !busy && (!forDevice || checkId) && (
        <form className="row" onSubmit={submit}>
          <button disabled={sending}>{sending ? "Requesting…" : forDevice ? "Request review" : "Investigate"}</button>
        </form>
      )}
      {failed && <p role="alert">Could not refresh audit history.</p>}
      {message && <small role="status">{message}</small>}
      {history.jobs.slice(0, 5).map(job => (
        <div className="job" key={job.id}>
          <strong>Job #{job.id} · {job.status}</strong>
          {job.compared_at && <small>Review of {stamp(job.compared_at)} · Observation #{job.incident_id}</small>}
          <small>{job.provider} · {job.trigger} · {stamp(job.created_at)}
            {job.status === "deferred" && " · retry after " + stamp(job.next_attempt_at)}
          </small>
          {job.attempts.map(run => (
            <div key={run.id}>
              <button aria-expanded={audit?.id === run.id} onClick={() => select(run.id)}>
                #{run.id} · {run.model} · {run.status} {run.error_code} · {stamp(run.started_at)}
              </button>
              {["ollama", "muse"].includes(job.provider) && run.error_code && localErrors[run.error_code] &&
                <small>{localErrors[run.error_code]}</small>}
              {audit?.id === run.id && <AuditTrail audit={audit} />}
            </div>
          ))}
        </div>
      ))}
      {(offset > 0 || history.jobs.length > 5) && (
        <div className="row">
          <button disabled={offset === 0} onClick={() => setOffset(offset - 5)}>Newer jobs</button>
          <button disabled={history.jobs.length <= 5} onClick={() => setOffset(offset + 5)}>Older jobs</button>
        </div>
      )}
    </div>
  );
}
