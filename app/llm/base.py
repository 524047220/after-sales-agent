from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class Intent(StrEnum):
    REFUND = "refund"
    ORDER_LOOKUP = "order_lookup"
    LOGISTICS = "logistics"
    POLICY = "policy"
    ADDRESS_CHANGE = "address_change"
    UNKNOWN = "unknown"

    # Readable aliases for callers that use broader intent names.
    ORDER_QUERY = ORDER_LOOKUP
    POLICY_INQUIRY = POLICY


class ToolCall(BaseModel):
    """A tool proposal only; policy authorization and execution happen elsewhere."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_name: str = Field(min_length=1)
    arguments: dict[str, object] = Field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.tool_name

    @property
    def tool(self) -> str:
        return self.tool_name

    @property
    def args(self) -> dict[str, object]:
        return self.arguments


@runtime_checkable
class IntentClassifier(Protocol):
    def classify(self, message: str) -> Intent: ...


@runtime_checkable
class ToolPlanner(Protocol):
    def plan(
        self,
        message: str,
        context: Mapping[str, object],
    ) -> ToolCall | None: ...


@runtime_checkable
class Planner(IntentClassifier, ToolPlanner, Protocol):
    pass
