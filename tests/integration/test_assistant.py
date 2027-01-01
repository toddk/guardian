import json
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from guardian.agent.providers import Fake
from guardian.agent.schema import Decision
from guardian.agent.worker import investigate
from guardian.api import create_app
from guardian.collectors import Probe
from guardian.config import Settings
from guardian.enroll import issue
from guardian.storage import database, persist

pytestmark = pytest.mark.anyio
PATH = "/api/v1/assistant"
HEADERS = {"Origin": "https://localhost", "X-Guardian-Action": "dashboard"}


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path / "synthetic.sqlite3")
    cfg = Config("alembic.ini")
    cfg.attributes["engine"] = engine
    command.upgrade(cfg, "head")
    persist(engine, "external", time.time()-5, [
        Probe("dns", "private.example", "eth0", "9.9.9.9", "error", None, "timeout")])
    yield engine
    engine.dispose()


def client(config, store):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(config, store)),
                             base_url="https://localhost", headers=HEADERS)


async def enroll(api, store, thread):
    response = await api.post("/api/v1/admin/enroll", json={
        "code": issue(store), "password": "local synthetic password"})
    assert response.status_code == 204
    chat = (await api.get(PATH, params={"thread": thread})).json()
    return {"Idempotency-Key": str(uuid4()), "If-Match": chat["destination"]}


async def test_conversation_and_redaction(store, scope, monkeypatch):
    config = Settings(mode="live", live=scope, agent_provider="ollama", agent_active_probes=True,
                      ollama_host="192.168.1.50", agent_auto=False)
    thread = str(uuid4())
    params = {"thread": thread}
    request = {**params, "days": 1, "question": "How reliable was DNS?"}
    turns = []

    async def respond(self, req):
        assert req.url.host == config.ollama_host
        if req.method == "GET":
            assert req.url.path == "/api/status"
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        body = json.loads(req.content)
        assert all(key not in req.content for key in (b"private.example", b"9.9.9.9", b"eth0"))
        assert len(body["format"]["anyOf"]) == 1
        context = json.loads(body["messages"][1]["content"])
        assert not context["active_targets"]
        turns.append(context)
        decision = await Fake().next(context, 32000)
        return httpx.Response(200, json={
            "message": {"role": "assistant", "content": decision.model_dump_json()},
            "done": True, "done_reason": "stop", "prompt_eval_count": 350, "eval_count": 130,
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setattr("guardian.agent.ollama.linux.source_address", lambda *a, **kw: "192.168.1.73")
    async with client(config, store) as api:
        assert (await api.get(PATH, params=params)).status_code == 401
        headers = await enroll(api, store, thread)
        for values in [{"days": 90}, {"question": "     "}, {"question": "x"*401}, {"tool": "ping"}]:
            assert (await api.post(PATH, json={**request, **values}, headers=headers)).status_code == 422
        assert (await api.post(PATH, json=request, headers={**headers, "Origin": "https://bad.example"})).status_code == 403
        assert (await api.post(PATH, json=request, headers={**headers, "If-Match": "changed"})).status_code == 409
        response = await api.post(PATH, json=request, headers=headers)
        assert response.status_code == 202
        assert (await api.post(PATH, json=request, headers=headers)).json() == response.json()
        headers["Idempotency-Key"] = str(uuid4())
        assert (await api.post(PATH, json=request, headers=headers)).status_code == 409
        assert (await api.post(PATH+"/clear", params=params)).status_code == 409
        store.dispose()
        assert await investigate(store, config)
        assert not turns[0]["previous_turns"]
        assert (await api.get("/api/v1/incidents")).json() == []
        assert (await api.get("/api/v1/overview")).json()["incident_count"] == 0
        assert (await api.post("/api/v1/incidents/1/investigate", headers=headers)).status_code == 404
        request["question"] = "What about gateway?"
        assert (await api.post(PATH, json=request, headers=headers)).status_code == 202
        assert await investigate(store, config)
        assert turns[1]["previous_turns"][0]["question"] == turns[0]["question"]
        first, second = (await api.get(PATH, params=params)).json()["turns"]
        assert "Failed 1 of 1 attempts" in first["answer"]["summary"]
        assert second["status"] == "completed"
        assert (await api.post(PATH+"/clear", params=params)).status_code == 204
        with store.connect() as db:
            for table in ("network_events", "incidents", "jobs", "agent_runs", "tool_executions"):
                assert not db.scalar(text(f"SELECT count(*) FROM {table}"))
            assert db.scalar(text("SELECT count(*) FROM probe_results")) == 1


async def test_muse_inference_history_question(store, scope, monkeypatch):
    config = Settings(mode="live", live=scope, agent_provider="muse",
                      muse_host="192.168.1.50", agent_auto=False)
    thread = str(uuid4())
    requests = []

    async def respond(self, req):
        requests.append(req.url.path)
        assert req.url.host == config.muse_host and req.url.port == 8000
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "glimmer_1_5"}]})
        body = json.loads(req.content)
        context = json.loads(body["messages"][1]["content"])
        assert context["kind"] == "history_review"
        assert not any(value in req.content for value in (b"private.example", b"9.9.9.9", b"eth0"))
        decision = await Fake().next(context, 32000)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": decision.model_dump_json()}}],
            "usage": {"prompt_tokens": 200, "completion_tokens": 80},
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setattr("guardian.agent.muse.linux.source_address", lambda *a, **kw: "192.168.1.73")
    async with client(config, store) as api:
        headers = await enroll(api, store, thread)
        response = await api.post(PATH, headers=headers, json={
            "question": "How reliable was DNS?", "thread": thread, "days": 1})
        assert response.status_code == 202
        assert await investigate(store, config)
        answer = (await api.get(PATH, params={"thread": thread})).json()
        assert answer["provider"] == "muse"
        assert answer["turns"][0]["status"] == "completed"
        assert "Simulation · dns." in answer["turns"][0]["answer"]["summary"]
    assert requests == ["/v1/models", "/v1/chat/completions"]


@pytest.mark.parametrize("provider", ["disabled", "openai", "fake", "muse"])
async def test_chat_provider_and_tools(store, scope, provider):
    config = Settings(mode="live", live=scope, agent_provider=provider, agent_active_probes=True,
                      muse_host="192.168.1.50" if provider == "muse" else "")
    thread = str(uuid4())
    async with client(config, store) as api:
        headers = await enroll(api, store, thread)
        response = await api.post(PATH, headers=headers, json={
            "question": "Start probes", "thread": thread, "days": 7})
        if provider not in ("fake", "muse"):
            assert response.status_code == 403
            return
        assert response.status_code == 202
        if provider == "muse":
            return

        class Unsafe(Fake):
            async def next(self, context, remaining):
                return Decision(tool="test_connectivity", target="gateway", device_id=None, findings=None)

        with patch("guardian.agent.tools.Dispatcher.diagnostic") as active:
            assert await investigate(store, config, Unsafe())
            active.assert_not_called()
        turn, = (await api.get(PATH, params={"thread": thread})).json()["turns"]
        assert turn["error"] == "snapshot_only" and turn["answer"] is None
