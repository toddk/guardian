from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1, max_length=500)]
Ref = Annotated[str, Field(pattern=r"^(opening|recovery|tool)-[0-9]+(-[0-9]+)?$", max_length=48)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Hypothesis(Strict):
    description: Text
    supporting: list[Ref] = Field(min_length=1, max_length=8)
    contradicting: list[Ref] = Field(max_length=8)


class Findings(Strict):
    incident_id: int
    summary: Text
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=4)
    confidence: Literal["low", "medium", "high"]
    limitations: list[Text] = Field(min_length=1, max_length=5)
    recommended_next_steps: list[Text] = Field(min_length=1, max_length=5)
    status: Literal["resolved", "inconclusive", "deferred"]


class Decision(Strict):
    tool: str
    target: str | None
    device_id: int | None
    findings: Findings | None


class Denied(Exception):
    """Only constant policy codes may cross the audit boundary."""


class Unavailable(Exception):
    """Retryable provider failure."""
