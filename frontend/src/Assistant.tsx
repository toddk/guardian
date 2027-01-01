import { useEffect, useRef, useState, type FormEvent } from "react";
import { investigationHeaders, investigationPending, managementHeaders, read } from "./data.ts";
import { Modal } from "./Modal.tsx";

type Turn = {
  job: number; question: string; days: number; status: string; error: string | null;
  facts: { id: string; kind: string; detail: string }[];
  answer: null | { summary: string; confidence: string;
    hypotheses: { description: string; supporting: string[]; contradicting: string[] }[];
    limitations: string[]; recommended_next_steps: string[] };
};
type Chat = { provider: string; destination: string; turns: Turn[] };
const starters = ["How reliable was DNS?", "When was HTTPS slowest?", "What incidents were recorded?"];
const period = (days: number) => days === 1 ? "24 hours" : days + " days";

function Exchange({ turn }: { turn: Turn }) {
  const answer = turn.answer;
  const cited = new Set(answer?.hypotheses.flatMap(h => [...h.supporting, ...h.contradicting]));
  return <article>
    <div className="question"><small>You · {period(turn.days)}</small>{turn.question}</div>
    <strong>Guardian</strong>
    {answer ? <>
      <p>{answer.summary}</p>
      <small>{answer.confidence} confidence · {answer.limitations.join(" ")}</small>
      <p>{answer.recommended_next_steps.join(" ")}</p>
    </> : <p role="status">{investigationPending(turn.status)
      ? "Job #" + turn.job + " · " + turn.status + (turn.status === "deferred" ? " · Waiting for retry" : "…")
      : "No answer · " + (turn.error ?? turn.status).replaceAll("_"," ")}</p>}
    <details>
      <summary>{answer ? "Review citations and evidence" : "View recorded evidence"}</summary>
      {answer?.hypotheses.map((h,i) => <p key={i}>{h.description}
        <small>Supporting · {h.supporting.join(", ")}</small>
        {!!h.contradicting.length && <small>Contradicting · {h.contradicting.join(", ")}</small>}
      </p>)}
      {turn.facts.map(f => <p key={f.id} className={cited.has(f.id) ? "cited" : ""}>
        <strong>{f.id} · {f.kind.toUpperCase()}</strong> {f.detail}
      </p>)}
    </details>
  </article>;
}

export function Assistant({thread, close, settings, reset}: {
  thread: string; close: () => void; settings: () => void; reset: () => void;
}) {
  const [chat, show] = useState<Chat>();
  const [days, windowDays] = useState(1);
  const [question, write] = useState("");
  const [error, report] = useState("");
  const [sending, send] = useState(false);
  const [revision, reload] = useState(0);
  const transcript = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const request = useRef({ body: "", key: "" });
  const busy = sending || !!chat?.turns.some(t => investigationPending(t.status));
  function refresh() { report(""); reload(n => n+1); }
  useEffect(() => {
    let active = true;
    let timer: number;
    async function load() {
      try {
        const data = await read<Chat>("assistant?thread=" + thread);
        if (!active) return;
        show(data);
        if (data.turns.some(t => investigationPending(t.status))) timer = window.setTimeout(load, 2500);
      } catch { if (active) report("Could not load this conversation."); }
    }
    load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [thread, revision]);
  const last = chat?.turns.at(-1);
  useEffect(() => {
    const el = transcript.current;
    if (el?.lastElementChild instanceof HTMLElement) el.scrollTop = el.lastElementChild.offsetTop;
  }, [last?.job, last?.status]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!chat || busy || question.trim().length < 3) return;
    const body = JSON.stringify({thread, days, question: question.trim()});
    if (request.current.body !== body) request.current = { body, key: crypto.randomUUID() };
    send(true);
    try {
      const response = await fetch("/api/v1/assistant", {method: "POST", body,
        headers: {...investigationHeaders(request.current.key), "Content-Type": "application/json",
          "If-Match": chat.destination}, redirect: "error", signal: AbortSignal.timeout(8000)});
      if (response.ok) {
        request.current.body = ""; write(""); show(undefined); refresh();
      } else if (response.status === 405) report("Refresh the Guardian HTTPS proxy to allow assistant requests.");
      else if (response.status === 409) report("Another question is active or settings changed. Refresh before retrying.");
      else if (response.status === 429) report("Wait a minute before asking another question.");
      else report("Question rejected. Check your session and local model settings.");
    } catch { report("Could not confirm submission. Refresh to check the conversation."); }
    finally {send(false);}
  }

  async function clear() {
    if (!confirm("Delete this conversation and its investigation records from Guardian?")) return;
    send(true);
    try {
      const response = await fetch("/api/v1/assistant/clear?thread=" + thread, {
        method: "POST", headers: managementHeaders(), redirect: "error", signal: AbortSignal.timeout(8000)});
      if (!response.ok) throw Error();
      show(undefined); write(""); report(""); reset();
    } catch { report("Could not clear the conversation."); }
    finally { send(false); }
  }

  return <Modal title="Ask Guardian" className="assistant" close={close}>
    {error && <p role="alert">{error} <button onClick={refresh}>Refresh</button></p>}
    {!chat ? !error && <p>Loading…</p> : !["ollama","muse","fake"].includes(chat.provider) ? <>
      <p>Choose Ollama or Muse Inference in Settings → Investigations to ask about network history.
        Questions stay off cloud providers. The simulator also works offline.</p>
      <button onClick={settings}>Open Settings</button>
    </> : <>
      <div className="row">
        <small>{chat.provider === "fake" ? "Offline simulation · Sample responses" :
          chat.provider === "muse" ? "Local Muse Inference · No cloud fallback" :
          "Local Ollama · No cloud fallback"}</small>
        {!!last && <button disabled={busy} onClick={clear}>Clear conversation</button>}
      </div>
      <div className="transcript" ref={transcript}>
        {chat.turns.map(turn => <Exchange key={turn.job} turn={turn} />)}
      </div>
      {!last && <>
        <h3>What would you like to check?</h3>
        <div className="row">{starters.map(q => <button key={q} onClick={() => {
          write(q); input.current?.focus();
        }}>{q}</button>)}</div>
      </>}
      <form onSubmit={submit}>
        <label>History<select value={days} disabled={busy} onChange={e => windowDays(Number(e.target.value))}>
          {[1,7,30].map(n => <option key={n} value={n}>{period(n)}</option>)}
        </select></label>
        <label>{last ? "Follow-up question" : "Question"}<input ref={input} value={question} required
          minLength={3} maxLength={400} disabled={busy} placeholder="Ask about DNS, latency or incidents"
          onChange={e => write(e.target.value)} /></label>
        <button className="ask" disabled={busy || question.trim().length < 3}>Ask</button>
      </form>
      <small>Shows the last 12 questions. Uses recorded checks and the last two completed exchanges. Questions and answers are stored
        locally with investigation records. Leave out secrets and personal details.</small>
    </>}
  </Modal>;
}
