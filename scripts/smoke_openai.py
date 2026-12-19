"""One opt-in OpenAI request with synthetic input, independent of any deployment."""
import asyncio
import os

from guardian.agent.providers import OpenAIProvider
from guardian.agent.schema import Denied, Unavailable


async def main() -> None:
    if os.getenv("GUARDIAN_REAL_SMOKE") != "1":
        raise SystemExit("Set GUARDIAN_REAL_SMOKE=1 to authorize one billable synthetic request.")
    provider = OpenAIProvider()
    if provider.model == "unconfigured" or not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("Set GUARDIAN_MODEL and OPENAI_API_KEY first.")
    try:
        decision = await asyncio.wait_for(provider.next({
            "incident_id": 1, "kind": "gateway", "state": "open", "calls_remaining": 1,
            "active_targets": [], "results": [], "evidence": [
                {"id": "opening-1", "target": "gateway", "status": "error", "error": "timeout"}
            ],
        }, 16000), timeout=60)
    except (Denied, Unavailable, ImportError, OSError, ValueError) as error:
        raise SystemExit(f"Smoke test failed ({type(error).__name__}).") from None
    report = decision.findings
    if (decision.tool != "record_findings" or not report or report.incident_id != 1
            or report.status == "resolved" or any(
                set(h.supporting) != {"opening-1"} or h.contradicting for h in report.hypotheses
            )):
        raise SystemExit("The model did not return supported findings.")
    print(f"Validated synthetic response using {provider.input_tokens + provider.output_tokens} tokens.")


if __name__ == "__main__":
    asyncio.run(main())
