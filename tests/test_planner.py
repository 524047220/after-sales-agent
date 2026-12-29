from __future__ import annotations

import json
from collections.abc import Mapping

import pytest

from app.llm.base import Intent, ToolCall
from app.llm.openai_planner import OpenAIPlanner
from app.llm.rule_planner import RulePlanner
from app.llm.scripted_planner import ScriptedPlanner


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("订单 ORD-1001 要退款 88.50 元", Intent.REFUND),
        ("帮我查一下订单 ORD-1001", Intent.ORDER_LOOKUP),
        ("订单 ORD-1001 改地址到 上海市徐汇区测试路88号", Intent.ADDRESS_CHANGE),
        ("ORD-1001 的快递到哪了", Intent.LOGISTICS),
        ("售后退款政策是什么", Intent.POLICY),
    ],
)
def test_rule_planner_classifies_supported_intents(
    message: str, expected: Intent
) -> None:
    assert RulePlanner().classify(message) is expected


def test_rule_planner_builds_refund_call_in_integer_cents() -> None:
    call = RulePlanner().plan(
        "订单 ORD-1001 要退款 88.50 元，商品有质量问题",
        {},
    )

    assert call == ToolCall(
        tool_name="request_refund",
        arguments={
            "order_id": "ORD-1001",
            "amount_cents": 8_850,
            "reason": "订单 ORD-1001 要退款 88.50 元，商品有质量问题",
        },
    )


def test_rule_planner_uses_context_for_order_lookup() -> None:
    call = RulePlanner().plan("物流到哪里了？", {"order_id": "ORD-2002"})

    assert call == ToolCall(
        tool_name="lookup_order",
        arguments={"order_id": "ORD-2002"},
    )


def test_rule_planner_builds_policy_lookup_call() -> None:
    call = RulePlanner().plan("请解释退款政策", {})

    assert call == ToolCall(
        tool_name="lookup_policy",
        arguments={"query": "请解释退款政策"},
    )


def test_rule_planner_builds_address_change_call() -> None:
    call = RulePlanner().plan(
        "订单 ORD-1001 改地址到 上海市徐汇区测试路88号",
        {},
    )

    assert call == ToolCall(
        tool_name="update_address",
        arguments={
            "order_id": "ORD-1001",
            "new_address": "上海市徐汇区测试路88号",
        },
    )


def test_rule_planner_returns_no_call_when_new_address_is_missing() -> None:
    assert RulePlanner().plan("订单 ORD-1001 改地址", {}) is None


@pytest.mark.parametrize(
    "message",
    [
        "我要退款",
        "订单 ORD-1001 要退款",
        "请查询订单",
    ],
)
def test_rule_planner_returns_no_call_when_required_parameters_are_missing(
    message: str,
) -> None:
    assert RulePlanner().plan(message, {}) is None


def test_openai_planner_parses_normal_json_without_network() -> None:
    def completion(payload: Mapping[str, object]) -> str:
        assert payload["model"] == "test-model"
        return json.dumps(
            {
                "tool_name": "request_refund",
                "arguments": {
                    "order_id": "ORD-3003",
                    "amount_cents": 12_345,
                    "reason": "damaged",
                },
            }
        )

    planner = OpenAIPlanner(
        api_key="test-key",
        model="test-model",
        completion_fn=completion,
    )

    assert planner.timeout_seconds == 3.0
    assert planner.plan("anything", {}) == ToolCall(
        tool_name="request_refund",
        arguments={
            "order_id": "ORD-3003",
            "amount_cents": 12_345,
            "reason": "damaged",
        },
    )


def test_openai_planner_falls_back_when_json_is_invalid() -> None:
    planner = OpenAIPlanner(
        api_key="test-key",
        completion_fn=lambda payload: "not json",
    )

    call = planner.plan("订单 ORD-4004 要退款 16.80 元", {})

    assert call is not None
    assert call.tool_name == "request_refund"
    assert call.arguments["order_id"] == "ORD-4004"
    assert call.arguments["amount_cents"] == 1_680


def test_openai_planner_falls_back_on_timeout() -> None:
    def completion(payload: Mapping[str, object]) -> str:
        raise TimeoutError("request timed out")

    planner = OpenAIPlanner(api_key="test-key", completion_fn=completion)

    call = planner.plan("ORD-5005 的物流到哪了", {})

    assert call == ToolCall(
        tool_name="lookup_order",
        arguments={"order_id": "ORD-5005"},
    )


def test_openai_planner_falls_back_on_network_error() -> None:
    def completion(payload: Mapping[str, object]) -> str:
        raise ConnectionError("network unavailable")

    planner = OpenAIPlanner(api_key="test-key", completion_fn=completion)

    call = planner.plan("订单 ORD-6006 要退款 20 元", {})

    assert call is not None
    assert call.arguments["order_id"] == "ORD-6006"
    assert call.arguments["amount_cents"] == 2_000


def test_scripted_planner_returns_results_in_queue_order() -> None:
    first = ToolCall(tool_name="lookup_order", arguments={"order_id": "ORD-7007"})
    planner = ScriptedPlanner([first, None])

    assert planner.plan("first", {}) == first
    assert planner.plan("second", {}) is None
    with pytest.raises(IndexError, match="ScriptedPlanner exhausted"):
        planner.plan("third", {})
