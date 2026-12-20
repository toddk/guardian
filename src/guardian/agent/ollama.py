"""Local-only Ollama inference over a single authorized LAN connection."""
import json
from ipaddress import IPv4Address
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from guardian.agent.providers import INSTRUCTIONS
from guardian.agent.schema import Decision, Denied, Unavailable
from guardian.agent.tools import TOOLS, Record
from guardian.collectors import linux
from guardian.config import Live


class Message(BaseModel):
    role: Literal["assistant"]
    content: str


class Completion(BaseModel):
    model_config = ConfigDict(strict=True)
    message: Message
    done: Literal[True]
    done_reason: Literal["stop"]
    prompt_eval_count: int = Field(ge=1, le=1000000)
    eval_count: int = Field(ge=1, le=1000000)


async def bounded(response: httpx.Response) -> bytes:
    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
        raise Unavailable()
    body = bytearray()
    async for block in response.aiter_bytes():
        if len(body) + len(block) > 65536:
            raise Denied("invalid_output")
        body.extend(block)
    return bytes(body)


class OllamaProvider:
    def __init__(self, scope: Live, host: str, model: str) -> None:
        self.scope = scope
        self.host = IPv4Address(host)
        self.model = model
        self.input_tokens = 0
        self.output_tokens = 0

    async def next(self, context: Record, remaining: int) -> Decision:
        cap = min(1200, remaining // 2)
        schema = Decision.model_json_schema()
        schema["properties"]["tool"]["enum"] = list(TOOLS)
        payload = {
            "model": self.model, "stream": False, "think": False, "format": schema,
            "options": {"temperature": 0, "num_predict": cap, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": json.dumps(context, separators=(",", ":"))},
            ],
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        if cap < 128 or len(body) + cap + 512 > remaining:
            raise Denied("token_limit")
        if not self.scope.permitted(self.host) or self.host == self.scope.gateway:
            raise Denied("target_denied")
        try:
            source = linux.source_address(self.scope, connected_only=True)
            if source == str(self.host):
                raise Denied("target_denied")
            transport = httpx.AsyncHTTPTransport(local_address=source, trust_env=False, retries=0)
            async with httpx.AsyncClient(
                base_url=f"http://{self.host}:11434", transport=transport,
                headers={"Accept-Encoding": "identity"}, timeout=httpx.Timeout(60, connect=3),
                trust_env=False, follow_redirects=False,
            ) as client:
                # Send no prompt until the server confirms local-only mode on every turn.
                async with client.stream("GET", "/api/status", timeout=3) as response:
                    if response.status_code == 404:
                        raise Denied("ollama_status_unsupported")
                    status = json.loads(await bounded(response))
                    cloud = status.get("cloud") if isinstance(status, dict) else None
                    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
                        raise Denied("ollama_local_only_required")
                async with client.stream("POST", "/api/chat", content=body,
                                         headers={"Content-Type": "application/json"}) as response:
                    if response.status_code == 404:
                        raise Denied("ollama_model_missing")
                    result = Completion.model_validate_json(await bounded(response))
        except ValidationError:
            raise
        except (httpx.HTTPError, OSError, ValueError, RuntimeError):
            raise Unavailable() from None
        self.input_tokens += result.prompt_eval_count
        self.output_tokens += result.eval_count
        if result.eval_count > cap:
            raise Denied("token_limit")
        return Decision.model_validate_json(result.message.content)
