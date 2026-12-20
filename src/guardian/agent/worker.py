import asyncio
import logging
import time

from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from guardian.agent.providers import Fake, OpenAIProvider, Provider
from guardian.agent.queue import claim, finish
from guardian.agent.schema import Denied, Unavailable
from guardian.agent.tools import Dispatcher
from guardian.config import Settings
from guardian.preferences import effective

logger = logging.getLogger(__name__)


async def investigate(engine: Engine, settings: Settings, provider: Provider | None = None) -> bool:
    """One leased attempt. No database transaction spans model or network I/O."""
    if settings.agent_provider == "disabled":
        return False
    if provider is None:
        provider = Fake() if settings.agent_provider == "fake" else OpenAIProvider(settings.agent_model)
    task = claim(engine, settings, provider.model, time.time())
    if task is None:
        return False
    error = None
    outcome = None
    retry = False
    try:
        async with asyncio.timeout(settings.agent_seconds):
            dispatcher = Dispatcher(engine, settings, task)
            for _ in range(settings.agent_max_calls):
                remaining = settings.agent_token_limit - provider.input_tokens - provider.output_tokens
                if remaining <= 0:
                    raise Denied("token_limit")
                decision = await provider.next(dispatcher.context(), remaining)
                with engine.begin() as db:
                    db.execute(text("""
                        UPDATE agent_runs SET input_tokens=:inputs,output_tokens=:outputs
                        WHERE id=:run AND status='running'
                    """), {"inputs": provider.input_tokens, "outputs": provider.output_tokens,
                           "run": task.run})
                if provider.input_tokens + provider.output_tokens > settings.agent_token_limit:
                    raise Denied("token_limit")
                report = await dispatcher.dispatch(decision)
                if report:
                    outcome = report.model_dump()
                    if report.status == "deferred":
                        error, retry = "model_deferred", True
                    break
            else:
                raise Denied("tool_limit")
    except Denied as exc:
        error = str(exc)
    except ValidationError:
        error = "invalid_output"
    except TimeoutError:
        error, retry = "timeout", True
    except (Unavailable, ImportError):
        error, retry = "provider_unavailable", True
    except (OSError, RuntimeError, ValueError, SQLAlchemyError):
        error, retry = "investigation_error", True
    except Exception:
        # Release the lease before the worker reports an unexpected provider failure.
        finish(engine, task, time.time(), "investigation_error", None, retry=True)
        raise
    finish(engine, task, time.time(), error, outcome, retry)
    return True


async def consume(engine: Engine, settings: Settings) -> None:
    while True:
        try:
            await investigate(engine, effective(engine, settings))
        except Exception as error:  # noqa: BLE001
            # A provider bug must never cancel the collector in our TaskGroup.
            logger.error("Investigation worker unavailable (%s)", type(error).__name__)
        await asyncio.sleep(2)
