from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.request import Request, urlopen

from app.llm.base import Intent, Planner, ToolCall
from app.llm.rule_planner import RulePlanner

CompletionFn = Callable[[Mapping[str, object]], str | Mapping[str, object]]

_FENCED_JSON_PATTERN = re.compile(
    r"^\s*```(?:json)?\s*(?P<body>.*?)\s*```\s*$",
    re.IGNORECASE | re.DOTALL,
)

_PLAN_SYSTEM_PROMPT = """You plan e-commerce after-sales tool proposals.
Return JSON only with this shape:
{"tool_name": "<lookup_order|lookup_policy|request_refund|update_address>"|null,
 "arguments": {}}.
Never execute tools. Use integer amount_cents, never floating point amounts.
If required parameters are missing, return {"tool_name": null, "arguments": {}}.
"""

_INTENT_SYSTEM_PROMPT = """Classify the e-commerce after-sales message.
Return JSON only with this shape:
{"intent": "<refund|order_lookup|logistics|policy|address_change|unknown>"}.
"""


class OpenAIPlanner:
    """OpenAI-compatible planner with a deterministic RulePlanner fallback."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout_seconds: float = 3.0,
        completion_fn: CompletionFn | None = None,
        fallback: Planner | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = float(timeout_seconds)
        self._completion_fn = completion_fn
        self._fallback = fallback or RulePlanner()

    def classify(self, message: str) -> Intent:
        payload = self._build_payload(_INTENT_SYSTEM_PROMPT, message)
        try:
            result = self._parse_json_object(self._complete(payload))
            raw_intent = result.get("intent")
            if not isinstance(raw_intent, str):
                raise ValueError("intent must be a string")
            return Intent(raw_intent)
        except (OSError, TypeError, ValueError):
            return self._fallback.classify(message)

    def plan(
        self,
        message: str,
        context: Mapping[str, object],
    ) -> ToolCall | None:
        user_content = json.dumps(
            {"message": message, "context": dict(context)},
            ensure_ascii=False,
            default=str,
        )
        payload = self._build_payload(_PLAN_SYSTEM_PROMPT, user_content)
        try:
            result = self._parse_json_object(self._complete(payload))
            return self._parse_tool_call(result)
        except (OSError, TypeError, ValueError):
            return self._fallback.plan(message, context)

    def _build_payload(self, system_prompt: str, user_content: str) -> dict[str, object]:
        return {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }

    def _complete(self, payload: Mapping[str, object]) -> str | Mapping[str, object]:
        if self._completion_fn is not None:
            return self._completion_fn(payload)
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required when completion_fn is not provided")

        endpoint = self._chat_completions_url()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=self.timeout_seconds) as response:
            return response.read().decode("utf-8")

    def _chat_completions_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    @classmethod
    def _parse_json_object(
        cls,
        response: str | Mapping[str, object],
    ) -> Mapping[str, object]:
        if isinstance(response, Mapping):
            choices = response.get("choices")
            if isinstance(choices, list) and choices:
                choice = choices[0]
                if not isinstance(choice, Mapping):
                    raise ValueError("completion choice must be an object")
                message = choice.get("message")
                if not isinstance(message, Mapping):
                    raise ValueError("completion message must be an object")
                response = message.get("content")
            else:
                return response

        if not isinstance(response, str):
            raise ValueError("completion content must be a string")

        content = response.strip()
        fenced_match = _FENCED_JSON_PATTERN.match(content)
        if fenced_match is not None:
            content = fenced_match.group("body")

        parsed: Any = json.loads(content)
        if not isinstance(parsed, Mapping):
            raise ValueError("completion content must contain a JSON object")
        return parsed

    @classmethod
    def _parse_tool_call(cls, result: Mapping[str, object]) -> ToolCall | None:
        tool_name = result.get("tool_name")
        if tool_name is None and "tool_name" not in result:
            raise ValueError("tool_name is required")
        if tool_name is None:
            return None
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")

        arguments = result.get("arguments", {})
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, Mapping):
            raise ValueError("arguments must be an object")

        return ToolCall(tool_name=tool_name.strip(), arguments=dict(arguments))
