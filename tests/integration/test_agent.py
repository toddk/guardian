import asyncio
import json
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dashboard import DashboardTransport
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from sqlalchemy import text

from guardian.agent.ollama import decision_schema
from guardian.agent.providers import Fake
from guardian.agent.queue import claim, enqueue, finish
from guardian.agent.schema import Decision, Unavailable
from guardian.agent.tools import Dispatcher
from guardian.agent.worker import consume, investigate
from guardian.api import create_app
from guardian.collectors import Neighbor, Probe
from guardian.collectors.fixture import Fixtures
from guardian.config import Settings
from guardian.storage import database, persist
from guardian.worker import run_once

pytestmark = pytest.mark.anyio


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path / "agent.db")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def settings():
    return Settings(agent_provider="fake")


def outage(store, settings):
    for t in range(4):
        persist(store, "gateway", time.time()-10+t,
                [Probe("gateway", "192.0.2.1", "demo0", None, "error", None, "timeout")],
                "degraded", settings=settings)


def query(store, sql):
    with store.connect() as db:
        return db.execute(text(sql)).one()


def api(store, settings):
    return httpx.AsyncClient(transport=DashboardTransport(app=create_app(settings, store)),
                             base_url="http://localhost/api/v1/")


def choose(tool, target=None, device_id=None):
    return Decision(tool=tool, target=target, device_id=device_id, findings=None)


async def test_auto_fixture_to_audited_outcome(store, settings):
    fixture = Fixtures(outage=True)
    for _ in range(4):
        await run_once(store, fixture, "gateway", settings=settings)
    assert query(store, "SELECT trigger,status FROM jobs") == ("automatic", "queued")
    assert await investigate(store, settings)
    assert not await investigate(store, settings)
    async with api(store, settings) as client:
        history = (await client.get("incidents/1/investigations")).json()
        assert history["jobs"][0]["status"] == "completed"
        run = (await client.get("agent-runs/1")).json()
        assert run["outcome"]["incident_id"] == 1
        assert run["outcome"]["status"] == "inconclusive"
        assert len(run["context"]) == 3
        assert [t["tool"] for t in run["tools"]] == [
            "get_probe_history", "get_network_baseline", "record_findings"]
        assert all(t["decision"] == "allowed" for t in run["tools"])
        assert (await client.get("agent-runs/999")).status_code == 404
        assert (await client.get("incidents/1")).json()["state"] == "open"


async def test_disabled_and_manual_authentication(store, monkeypatch):
    token = "a" * 40
    monkeypatch.setenv("GUARDIAN_ADMIN_TOKEN", token)
    settings = Settings()
    outage(store, settings)
    assert query(store, "SELECT count(*) FROM jobs")[0] == 0
    assert not await investigate(store, settings)
    path = "incidents/1/investigate"
    headers = {"Idempotency-Key": str(uuid4())}
    async with api(store, settings) as client:
        assert (await client.post(path, headers=headers)).status_code == 403
    settings = Settings(agent_provider="fake", agent_auto=False)
    async with api(store, settings) as client:
        assert (await client.post(path, headers=headers)).status_code == 401
        headers["Authorization"] = f"Bearer {token}"
        assert (await client.post(path, headers={**headers, "Origin": "https://other.example"})).status_code == 403
        assert (await client.post(path, headers=headers)).status_code == 202
        other = {**headers, "Idempotency-Key": str(uuid4())}
        assert (await client.post(path, headers=other)).status_code == 409
        assert (await client.post(path, headers=headers)).json() == {"job_id": 1}
        assert await investigate(store, settings)
        assert (await client.post(path, headers=headers)).json() == {"job_id": 1}
        headers["Idempotency-Key"] = str(uuid4())
        assert (await client.post(path, headers=headers)).status_code == 429
        assert token not in (await client.get("agent-runs/1")).text


async def test_restart_lease_fence_and_no_overlap(store, settings):
    outage(store, settings)
    now = time.time()
    first = claim(store, settings, "first", now)
    assert first and claim(store, settings, "second", now+1) is None
    store.dispose()
    second = claim(store, settings, "second", now+80)
    assert second.job == first.job and second.attempt == 2
    finish(store, first, now+81, None, {"late": True})
    assert query(store, "SELECT status,outcome FROM agent_runs WHERE id=1") == ("interrupted", None)
    assert query(store, "SELECT status FROM jobs")[0] == "running"
    finish(store, second, now+82, None, None)
    assert query(store, "SELECT status FROM jobs")[0] == "completed"


async def test_provider_bug_releases_lease_and_worker_continues(store, settings, caplog):
    class ProviderBug(Exception):
        pass

    outage(store, settings)
    with (
        patch.object(Fake, "next", side_effect=ProviderBug("private detail")),
        patch("guardian.agent.worker.asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
        pytest.raises(asyncio.CancelledError),
    ):
        await consume(store, settings)
    assert query(store, "SELECT status,lease_until FROM jobs") == ("deferred", None)
    assert query(store, "SELECT error_code FROM agent_runs") == ("investigation_error",)
    assert "ProviderBug" in caplog.text and "private detail" not in caplog.text


class Offline(Fake):
    async def next(self, context, remaining):
        raise Unavailable("private provider detail")


async def test_offline_backoff_and_continued_collection(store, settings):
    outage(store, settings)
    assert await investigate(store, settings, Offline())
    row = query(store, "SELECT * FROM jobs")
    assert row.status == "deferred" and row.next_attempt_at > time.time()+25
    assert not await investigate(store, settings, Offline())
    fixture = Fixtures()
    for _ in range(2):
        assert await run_once(store, fixture, "gateway", settings=settings)
    assert query(store, "SELECT state FROM incidents")[0] == "recovered"
    for _ in range(2):
        with store.begin() as db:
            db.execute(text("UPDATE jobs SET next_attempt_at=0"))
        assert await investigate(store, settings, Offline())
    assert query(store, "SELECT status,attempts FROM jobs") == ("failed", 3)
    assert not await investigate(store, settings, Offline())


@pytest.mark.parametrize("call", [
    choose("shell", "secret"), choose("get_device_history", device_id=555),
    choose("test_connectivity", "http://169.254.169.254"), choose("resolve_dns", "gateway"),
    choose("get_probe_history", "secret"), choose("resolve_dns", "unapproved.example"),
])
async def test_policy_denies_and_redacts(store, settings, call):
    class Adversary(Fake):
        async def next(self, context, remaining):
            return call

    cfg = settings.model_copy(update={"agent_active_probes": True})
    outage(store, cfg)
    with patch("guardian.agent.tools.Dispatcher.diagnostic") as active:
        await investigate(store, cfg, Adversary())
        active.assert_not_called()
    assert query(store, "SELECT decision,arguments FROM tool_executions") == ("denied", "{}")
    assert query(store, "SELECT status,outcome FROM agent_runs") == ("failed", None)


@pytest.mark.parametrize("invalid", ["wrong_id", "unknown_ref", "contradiction", "resolved"])
async def test_unsupported_findings(store, settings, invalid):
    class BadResult(Fake):
        async def next(self, context, remaining):
            step = await super().next(context, remaining)
            if step.findings:
                hypothesis = step.findings.hypotheses[0]
                if invalid == "wrong_id":
                    step.findings.incident_id += 1
                elif invalid == "unknown_ref":
                    hypothesis.supporting = ["tool-999-1"]
                elif invalid == "contradiction":
                    hypothesis.contradicting = hypothesis.supporting
                else:
                    step.findings.status = "resolved"
            return step

    outage(store, settings)
    await investigate(store, settings, BadResult())
    assert query(store, "SELECT status,outcome FROM agent_runs") == ("failed", None)
    assert query(store, "SELECT decision FROM tool_executions WHERE tool='record_findings'")[0] == "denied"


async def test_privacy_and_all_read_tools(store, settings):
    outage(store, settings)
    malicious = Neighbor("secret instructions", "secret interface", "192.168.1.9",
                         "00:00:11:22:aa:bb", "fixture", "secret.local", "secret vendor")
    persist(store, "inventory", time.time(), [malicious], settings=settings)
    assert query(store, "SELECT count(*) FROM jobs")[0] == 1
    task = claim(store, settings, "fake", time.time())
    dispatch = Dispatcher(store, settings, task)
    for tool in ["get_device_inventory", "get_network_baseline", "get_recent_events", "get_probe_history"]:
        await dispatch.dispatch(choose(tool))
    await dispatch.dispatch(choose("get_device_history", device_id=1))
    context = json.dumps(dispatch.context())
    for private in ("192.168", "192.0.2.1", "secret", malicious.mac, "demo0"):
        assert private not in context
    assert "device_id" in context


async def test_simulated_probes_and_rate_limit(store):
    settings = Settings(agent_provider="fake", agent_active_probes=True)
    outage(store, settings)
    dispatch = Dispatcher(store, settings, claim(store, settings, "fake", time.time()))
    with patch("guardian.agent.tools.linux.source_address") as source:
        await dispatch.dispatch(choose("test_connectivity", "gateway"))
        await dispatch.dispatch(choose("resolve_dns", "host-1"))
        from guardian.agent.schema import Denied
        with pytest.raises(Denied, match="probe_cooldown"):
            await dispatch.dispatch(choose("test_connectivity", "gateway"))
        source.assert_not_called()


@pytest.mark.parametrize("reason", ["timeout", "token_limit", "tool_limit"])
async def test_budgets(store, reason):
    class Loop(Fake):
        async def next(self, context, remaining):
            if reason == "timeout":
                await asyncio.sleep(2)
            if reason == "token_limit":
                self.input_tokens = remaining+1
            return choose("get_probe_history")

    settings = Settings(agent_provider="fake", agent_seconds=0.1)
    outage(store, settings)
    await investigate(store, settings, Loop())
    assert query(store, "SELECT error_code FROM agent_runs")[0] == reason
    assert query(store, "SELECT count(*) FROM tool_executions")[0] == (8 if reason == "tool_limit" else 0)


async def test_cloud_disabled_in_fixtures_and_missing_key_deferred(store, scope, monkeypatch):
    with pytest.raises(ValidationError):
        Settings(agent_provider="openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = Settings(mode="live", live=scope, agent_provider="openai")
    outage(store, config)
    await investigate(store, config)
    assert query(store, "SELECT status FROM jobs")[0] == "deferred"
    assert query(store, "SELECT error_code FROM agent_runs")[0] == "provider_unavailable"


async def test_provider_change_never_escalates_consent(store, scope, settings):
    with store.begin() as db:
        persist_item = Neighbor("test", "demo", "192.0.2.1", "02:01:02:03:04:05", "fixture")
        persist(store, "inventory", time.time(), [persist_item], settings=settings)
        enqueue(db, 1, "fake", time.time())
    config = Settings(mode="live", live=scope, agent_provider="openai")
    assert not await investigate(store, config)
    assert query(store, "SELECT status FROM jobs")[0] == "cancelled"


async def test_sdk_transport_when_installed(store, scope, monkeypatch):
    """Run the actual SDK against an intercepted Responses API in cloud-enabled CI."""
    pytest.importorskip("agents")
    monkeypatch.setenv("GUARDIAN_MODEL", "gpt-4.1-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-key-for-intercepted-http")
    config = Settings(mode="live", live=scope, agent_provider="openai")
    outage(store, config)
    calls = []

    async def intercept(self, request):
        calls.append(request)
        output = {
            "tool": "record_findings", "device_id": None, "target": None,
            "findings": {"incident_id": 1, "summary": "Three checks failed.",
                         "hypotheses": [{"description": "ICMP may be filtered.",
                                         "supporting": ["opening-1"], "contradicting": []}],
                         "limitations": ["Other traffic may work."], "confidence": "low",
                         "recommended_next_steps": ["Compare DNS."], "status": "inconclusive"}
        }
        return httpx.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 1700000000,
            "model": "gpt-4.1-mini", "status": "completed", "tools": [], "tool_choice": "auto",
            "parallel_tool_calls": False, "output": [{
                "type": "message", "id": "msg_test", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(output), "annotations": []}],
            }],
            "usage": {"input_tokens": 300, "output_tokens": 80, "total_tokens": 380,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    assert await investigate(store, config)
    request, = calls
    body = json.loads(request.content)
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert body["store"] is False and body["max_output_tokens"] <= 1200
    assert b"192.0.2.1" not in request.content and b"demo0" not in request.content
    assert query(store, "SELECT status,input_tokens,output_tokens FROM agent_runs") == (
        "completed", 300, 80)


async def test_live_probe_policy_reuses_bounded_collector(store, scope):
    cfg = Settings(mode="live", live=scope, agent_provider="fake", agent_active_probes=True)
    outage(store, cfg)
    dispatch = Dispatcher(store, cfg, claim(store, cfg, "fake", time.time()))
    with patch("guardian.agent.tools.linux.source_address", return_value="192.168.1.2"), \
            patch("guardian.agent.tools.resolve", return_value=[]) as dns, \
            patch("guardian.agent.tools.LiveCollector.external", return_value=[]) as endpoint:
        await dispatch.dispatch(choose("resolve_dns", "host-1"))
        await dispatch.dispatch(choose("test_connectivity", "host-2"))
    dns.assert_awaited_once_with(scope, scope.allowed_hosts[0], "192.168.1.2", cfg.timeout_seconds)
    endpoint.assert_awaited_once_with(scope.allowed_hosts[1], "192.168.1.2")


async def test_cloud_request_size_guard_never_sends_oversize(monkeypatch):
    from types import SimpleNamespace

    from guardian.agent.providers import OpenAIProvider
    from guardian.agent.schema import Denied

    monkeypatch.setenv("GUARDIAN_MODEL", "mock-model")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    agents = SimpleNamespace(
        ModelSettings=lambda **kwargs: kwargs, RunConfig=lambda **kwargs: kwargs,
        Agent=lambda **kwargs: kwargs, OpenAIResponsesModel=lambda **kwargs: kwargs,
    )

    async def run(agent, data, **kwargs):
        http = agent["model"]["openai_client"]["http_client"]
        await http.post("https://api.openai.com/v1/responses", content=data)

    agents.Runner = SimpleNamespace(run=run)
    openai = SimpleNamespace(AsyncOpenAI=lambda **kwargs: kwargs)
    with patch("guardian.agent.providers.sdk", return_value=(agents, openai)), \
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as send:
        with pytest.raises(Denied, match="token_limit"):
            await OpenAIProvider().next({"synthetic": "x" * 2000}, 1024)
        send.assert_not_called()


async def test_provider_wait_does_not_hold_sqlite_or_block_collector(store, settings):
    entered = asyncio.Event()
    resume = asyncio.Event()

    class Waiting(Fake):
        async def next(self, context, remaining):
            entered.set()
            await resume.wait()
            return await super().next(context, remaining)

    outage(store, settings)
    task = asyncio.create_task(investigate(store, settings, Waiting()))
    await asyncio.wait_for(entered.wait(), 1)
    try:
        assert await run_once(store, Fixtures(), "external", settings=settings)
        assert not task.done()
        assert not await investigate(store, settings)
    finally:
        resume.set()
        await task
    assert query(store, "SELECT count(*) FROM agent_runs")[0] == 1


async def test_retention_respects_pending_investigations(store, settings):
    from guardian.storage.retention import expire

    outage(store, settings)
    for _ in range(2):
        await run_once(store, Fixtures(), "gateway", settings=settings)
    future = time.time() + 200*86400
    expire(store, settings, future)
    assert query(store, "SELECT count(*) FROM incidents")[0] == 1
    await investigate(store, settings)
    assert query(store, "SELECT count(*) FROM tool_executions")[0] == 3
    expire(store, settings, future)
    for table in ("jobs", "agent_runs", "tool_executions"):
        assert query(store, f"SELECT count(*) FROM {table}")[0] == 0


def laptop(scope, **options):
    return Settings(mode="live", live=scope, agent_provider="ollama",
                    ollama_host="192.168.1.50", **options)


async def test_ollama_multistep_sanitized_and_audited(store, scope, monkeypatch):
    config = laptop(scope)
    outage(store, config)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    paths = []

    async def intercept(self, request):
        assert request.url.host == "192.168.1.50" and request.url.port == 11434
        assert "authorization" not in request.headers
        assert not any(v in request.content for v in (b"synthetic-secret", b"192.0.2.1", b"demo0"))
        paths.append(request.url.path)
        if request.url.path == "/api/status":
            assert request.method == "GET" and not request.content
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        assert request.method == "POST" and request.url.path == "/api/chat"
        body = json.loads(request.content)
        assert body["model"] == "qwen3:8b" and body["stream"] is False
        assert body["options"]["num_predict"] <= 1200
        validator = Draft202012Validator(body["format"])
        context = json.loads(body["messages"][1]["content"])
        decision = await Fake().next(context, 32000)
        validator.validate(decision.model_dump())
        assert not validator.is_valid(choose("get_probe_history", "gateway").model_dump())
        assert not validator.is_valid(choose("test_connectivity", "gateway").model_dump())
        assert not validator.is_valid(choose("record_findings").model_dump())
        if decision.findings:
            assert not validator.is_valid(dict(decision.model_dump(), device_id=1))
            assert not validator.is_valid(dict(decision.model_dump(), tool="get_probe_history"))
        return httpx.Response(200, json={
            "message": {"role": "assistant", "content": decision.model_dump_json()},
            "done": True, "done_reason": "stop", "prompt_eval_count": 120, "eval_count": 50,
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    with patch("guardian.agent.ollama.linux.source_address", return_value="192.168.1.73") as source, \
            patch("guardian.agent.worker.OpenAIProvider") as cloud:
        assert await investigate(store, config)
        cloud.assert_not_called()
        source.assert_called_with(scope, connected_only=True)
    assert paths == ["/api/status", "/api/chat"] * 3
    assert query(store, "SELECT model,status,input_tokens,output_tokens FROM agent_runs") == (
        "qwen3:8b", "completed", 360, 150)
    assert query(store, "SELECT count(*) FROM tool_executions")[0] == 3


@pytest.mark.parametrize(("case", "error", "posts"), [
    ("cloud", "ollama_local_only_required", 0),
    ("unknown", "ollama_local_only_required", 0),
    ("unsupported", "ollama_status_unsupported", 0),
    ("redirect", "provider_unavailable", 0),
    ("offline", "provider_unavailable", 0),
    ("missing", "ollama_model_missing", 1),
    ("malformed", "invalid_output", 1),
    ("oversize", "invalid_output", 1),
    ("denied", "unknown_tool", 1),
    ("wrong_fields", "invalid_arguments", 1),
    ("self", "target_denied", 0),
    ("budget", "token_limit", 0),
])
async def test_ollama_fails_closed(store, scope, monkeypatch, case, error, posts):
    config = laptop(scope, agent_token_limit=100 if case == "budget" else 32000)
    outage(store, config)
    requests = []

    async def intercept(self, request):
        requests.append(str(request.url))
        if case == "offline":
            raise httpx.ConnectError("fixture")
        if case == "redirect":
            return httpx.Response(307, headers={"Location": "https://external.invalid/"})
        if request.method == "GET":
            return httpx.Response(404 if case == "unsupported" else 200,
                                  json={"cloud": {"disabled": {"cloud": False, "unknown": "true"}
                                                    .get(case, True)}})
        if case == "missing":
            return httpx.Response(404)
        if case == "oversize":
            return httpx.Response(200, content=b"x"*65537)
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop", "prompt_eval_count": 7, "eval_count": 3,
            "message": {"role": "assistant", "content":
                        choose("get_probe_history", "secret").model_dump_json() if case == "wrong_fields"
                        else choose("unsupported_action").model_dump_json() if case == "denied" else "{"},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    source = config.ollama_host if case == "self" else "192.168.1.73"
    with patch("guardian.agent.ollama.linux.source_address", return_value=source), \
            patch("guardian.agent.worker.OpenAIProvider") as cloud:
        assert await investigate(store, config)
        cloud.assert_not_called()
    urls = [] if case in {"self", "budget"} else ["http://192.168.1.50:11434/api/status"]
    assert requests == urls + ["http://192.168.1.50:11434/api/chat"] * posts
    assert query(store, "SELECT error_code FROM agent_runs")[0] == error
    if case == "wrong_fields":
        assert query(store, "SELECT decision,arguments FROM tool_executions") == ("denied", "{}")
    status = "deferred" if error == "provider_unavailable" else "failed"
    assert query(store, "SELECT status,provider FROM jobs") == (status, "ollama")


async def test_ollama_never_retries_in_cloud(store, scope):
    local = laptop(scope)
    outage(store, local)
    with patch("guardian.agent.ollama.linux.source_address", side_effect=OSError):
        assert await investigate(store, local)
    assert query(store, "SELECT status FROM jobs")[0] == "deferred"
    with patch("guardian.agent.providers.sdk") as sdk:
        assert not await investigate(store, Settings(mode="live", live=scope, agent_provider="openai"))
        sdk.assert_not_called()
    assert query(store, "SELECT status FROM jobs")[0] == "cancelled"


def muse_laptop(scope, **options):
    return Settings(mode="live", live=scope, agent_provider="muse",
                    muse_host="192.168.1.50", **options)


async def test_muse_inference_multistep_sanitized_and_audited(store, scope, monkeypatch):
    config = muse_laptop(scope)
    outage(store, config)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    paths = []

    async def intercept(self, request):
        assert request.url.host == config.muse_host and request.url.port == 8000
        assert "authorization" not in request.headers
        assert not any(v in request.content for v in (b"synthetic-secret", b"192.0.2.1", b"demo0"))
        paths.append(request.url.path)
        if request.method == "GET":
            assert request.url.path == "/v1/models" and not request.content
            return httpx.Response(200, json={"data": [{"id": "glimmer_1_5"}]})
        assert request.method == "POST" and request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "glimmer_1_5" and body["stream"] is False
        assert body["response_format"] == {"type": "json_object"}
        assert body["reasoning_effort"] == "low" and body["max_tokens"] <= 1200
        context = json.loads(body["messages"][1]["content"])
        decision = await Fake().next(context, 32000)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": decision.model_dump_json()}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 50},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    with patch("guardian.agent.muse.linux.source_address", return_value="192.168.1.73") as source, \
            patch("guardian.agent.worker.OpenAIProvider") as cloud:
        assert await investigate(store, config)
        cloud.assert_not_called()
        source.assert_called_with(scope, connected_only=True)
    assert paths == ["/v1/models", "/v1/chat/completions"] * 3
    assert query(store, "SELECT model,status,input_tokens,output_tokens FROM agent_runs") == (
        "glimmer_1_5", "completed", 360, 150)
    assert query(store, "SELECT count(*) FROM tool_executions")[0] == 3


@pytest.mark.parametrize(("case", "error", "posts"), [
    ("unsupported", "muse_api_unsupported", 0),
    ("missing", "muse_model_missing", 0),
    ("offline", "provider_unavailable", 0),
    ("redirect", "provider_unavailable", 0),
    ("malformed", "invalid_output", 1),
    ("oversize", "invalid_output", 1),
    ("self", "target_denied", 0),
])
async def test_muse_inference_fails_closed(store, scope, monkeypatch, case, error, posts):
    config = muse_laptop(scope)
    outage(store, config)
    requests = []

    async def intercept(self, request):
        requests.append(str(request.url))
        if case == "offline":
            raise httpx.ConnectError("fixture")
        if request.method == "GET":
            if case == "unsupported":
                return httpx.Response(404)
            if case == "redirect":
                return httpx.Response(307, headers={"Location": "https://external.invalid/"})
            ids = [] if case == "missing" else ["glimmer_1_5"]
            return httpx.Response(200, json={"data": [{"id": model} for model in ids]})
        if case == "oversize":
            return httpx.Response(200, content=b"x" * 65537)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "{"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    source = config.muse_host if case == "self" else "192.168.1.73"
    with patch("guardian.agent.muse.linux.source_address", return_value=source), \
            patch("guardian.agent.worker.OpenAIProvider") as cloud:
        assert await investigate(store, config)
        cloud.assert_not_called()
    expected = [] if case == "self" else ["http://192.168.1.50:8000/v1/models"]
    if case in ("malformed", "oversize"):
        expected.append("http://192.168.1.50:8000/v1/chat/completions")
    assert requests == expected
    assert sum(url.endswith("/v1/chat/completions") for url in requests) == posts
    assert query(store, "SELECT error_code FROM agent_runs")[0] == error
    assert query(store, "SELECT provider FROM jobs")[0] == "muse"


async def test_local_permission_revoked_between_turns(store, scope, monkeypatch):
    config = laptop(scope)
    outage(store, config)
    calls = []

    async def intercept(self, request):
        calls.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        with store.begin() as db:
            db.execute(text("UPDATE administrator SET overrides=:raw"),
                       {"raw": json.dumps({"agent_provider": "disabled"})})
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop", "prompt_eval_count": 7, "eval_count": 3,
            "message": {"role": "assistant", "content": choose("get_probe_history").model_dump_json()},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    with patch("guardian.agent.ollama.linux.source_address", return_value="192.168.1.73"):
        assert await investigate(store, config)
    assert calls == ["/api/status", "/api/chat"]
    assert query(store, "SELECT error_code FROM agent_runs")[0] == "settings_changed"
    assert query(store, "SELECT count(*) FROM tool_executions")[0] == 0


def test_ollama_schema_scopes_each_tool_to_current_evidence():
    context = {"kind": "gateway", "calls_remaining": 3, "evidence": [{"device_id": 3}],
               "results": [{"records": [{"target": "service-4"}]}],
               "active_targets": ["gateway", "host-1"]}
    schema = decision_schema(context)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for valid in (choose("get_network_baseline"), choose("get_device_services", device_id=3),
                  choose("get_service_status", "service-4"), choose("resolve_dns", "host-1"),
                  choose("test_connectivity", "gateway")):
        validator.validate(valid.model_dump())
    for invalid in (choose("get_device_history", device_id=4), choose("get_device_services"),
                    choose("get_service_status", "service-5"), choose("resolve_dns", "gateway"),
                    choose("get_device_history", "host-1", 3), choose("get_recent_events", device_id=3)):
        assert not validator.is_valid(invalid.model_dump())
    for update in ({"kind": "device_review"}, {"calls_remaining": 1}):
        options = decision_schema({**context, **update})["anyOf"]
        assert [option["properties"]["tool"]["enum"] for option in options] == [["record_findings"]]


async def test_restriction_recurrence_recovery_and_private_evidence(store, scope):
    config = laptop(scope.model_copy(update={"restriction_control": "1.1.1.1"}))
    start = int(time.time()) - 3*86400

    def comparison(at, error="timeout"):
        rows = [Probe(role+"_"+protocol, "one.example", "eth0", address,
                      "error" if error else "ok", None, error)
                for role, address in (("router", "192.168.1.1"), ("public", "9.9.9.9"))
                for protocol in ("udp", "tcp")]
        rows.append(Probe("direct_https", "1.1.1.1", "eth0", None, "ok", 9))
        persist(store, "restriction", at, rows, settings=config)

    async with api(store, config) as dashboard:
        for day in range(3):
            now = start + day*86400
            # Simulate healthy intervening heartbeats without inserting a day of probes.
            with store.begin() as db:
                db.execute(text("UPDATE collectors SET completed_at=:t"), {"t": now-1})
            comparison(now, "ede_blocked")
            comparison(now+1)
            comparison(now+2)
            store.dispose()
            assert query(store, "SELECT count(*) FROM incidents WHERE state='open'")[0] == 0
            comparison(now+3)
            comparison(now+4)
            assert query(store, "SELECT count(*) FROM incidents WHERE state='open'")[0] == 1
            report = (await dashboard.get("overview")).json()["restriction"]
            assert report["signal"] and len(report["checks"]) == 5
            job = claim(store, config, "qwen3:8b", time.time())
            context = Dispatcher(store, config, job).context()
            assert context["kind"] == "restriction" and len(context["evidence"]) == 15
            assert context["evidence"][0]["kind"] == "router_udp"
            if day == 2:
                assert context["evidence"][-5]["recurring_days"] == 3
            assert all(secret not in json.dumps(context) for secret in
                       ["one.example", "192.168.1.1", "9.9.9.9", "1.1.1.1", "eth0"])
            finish(store, job, time.time(), "invalid_output", None)
            comparison(now+5, None)
            assert query(store, "SELECT count(*) FROM incidents WHERE state='open'")[0] == 1
            comparison(now+6, None)
            assert query(store, "SELECT count(*) FROM incidents WHERE state='open'")[0] == 0
        last = (await dashboard.get("incidents/3")).json()
        assert "3 days" in last["recommended_action"]
        assert len(last["recovery"]) == 10
        assert query(store, "SELECT count(*) FROM jobs")[0] == 3
