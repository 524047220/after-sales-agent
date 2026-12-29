from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping

from app.llm.base import Intent, ToolCall


class ScriptedPlanner:
    """Deterministic planner used by tests and offline evaluation."""

    def __init__(
        self,
        results: Iterable[ToolCall | None] = (),
        *,
        intents: Iterable[Intent] = (),
    ) -> None:
        self._results = deque(results)
        self._intents = deque(intents)
        for result in self._results:
            if result is not None and not isinstance(result, ToolCall):
                raise TypeError("scripted results must contain ToolCall or None")
        for intent in self._intents:
            if not isinstance(intent, Intent):
                raise TypeError("scripted intents must contain Intent values")

    def classify(self, message: str) -> Intent:
        if not self._intents:
            raise IndexError("ScriptedPlanner intent queue exhausted")
        return self._intents.popleft()

    def plan(
        self,
        message: str,
        context: Mapping[str, object],
    ) -> ToolCall | None:
        if not self._results:
            raise IndexError("ScriptedPlanner exhausted")
        return self._results.popleft()
