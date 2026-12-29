from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from app.llm.base import Intent, ToolCall

_ORDER_ID_PATTERN = re.compile(r"\b(?:ORD|ORDER)[-_]?\d+\b", re.IGNORECASE)
_AMOUNT_PATTERN = re.compile(
    r"(?:[¥￥]\s*(?P<prefix>\d+(?:\.\d{1,2})?))"
    r"|(?P<suffix>\d+(?:\.\d{1,2})?)\s*(?:元|块|人民币)"
)
_POLICY_KEYWORDS = (
    "政策",
    "规则",
    "规定",
    "条款",
    "多久到账",
    "到账时间",
    "退货条件",
)
_LOGISTICS_KEYWORDS = ("物流", "快递", "发货", "配送", "运单", "到哪", "签收")
_ORDER_KEYWORDS = ("订单", "查单", "购买", "买了", "订单号")
_REFUND_KEYWORDS = ("退款", "退钱", "退回")
_ADDRESS_KEYWORDS = (
    "改地址",
    "修改地址",
    "改收货地址",
    "修改收货地址",
    "换地址",
    "地址改到",
    "地址改成",
    "地址改为",
    "地址修改",
)
_ADDRESS_PATTERNS = (
    re.compile(
        r"(?:改|修改|更换|换)(?:收货)?地址(?:到|成|为|改成|改为)?\s*(?P<address>.+)$"
    ),
    re.compile(
        r"(?:收货)?地址(?:改到|改成|改为|修改为|修改成)\s*(?P<address>.+)$"
    ),
)
_ADDRESS_TRAILING = "。！!，,；; "


class RulePlanner:
    """Deterministic intent classification and tool planning fallback."""

    def classify(self, message: str) -> Intent:
        normalized = message.casefold()

        if any(keyword in normalized for keyword in _POLICY_KEYWORDS):
            return Intent.POLICY
        if any(keyword in normalized for keyword in _REFUND_KEYWORDS):
            return Intent.REFUND
        if any(keyword in normalized for keyword in _ADDRESS_KEYWORDS):
            return Intent.ADDRESS_CHANGE
        if any(keyword in normalized for keyword in _LOGISTICS_KEYWORDS):
            return Intent.LOGISTICS
        if any(keyword in normalized for keyword in _ORDER_KEYWORDS):
            return Intent.ORDER_LOOKUP
        return Intent.UNKNOWN

    def plan(
        self,
        message: str,
        context: Mapping[str, object],
    ) -> ToolCall | None:
        intent = self.classify(message)

        if intent is Intent.POLICY:
            return ToolCall(
                tool_name="lookup_policy",
                arguments={"query": message.strip()},
            )

        if intent is Intent.ADDRESS_CHANGE:
            order_id = self._extract_order_id(message, context)
            new_address = self._extract_new_address(message, context)
            if order_id is None or new_address is None:
                return None
            return ToolCall(
                tool_name="update_address",
                arguments={
                    "order_id": order_id,
                    "new_address": new_address,
                },
            )

        if intent in {Intent.ORDER_LOOKUP, Intent.LOGISTICS}:
            order_id = self._extract_order_id(message, context)
            if order_id is None:
                return None
            return ToolCall(
                tool_name="lookup_order",
                arguments={"order_id": order_id},
            )

        if intent is Intent.REFUND:
            order_id = self._extract_order_id(message, context)
            amount_cents = self._extract_amount_cents(message, context)
            if order_id is None or amount_cents is None:
                return None
            return ToolCall(
                tool_name="request_refund",
                arguments={
                    "order_id": order_id,
                    "amount_cents": amount_cents,
                    "reason": message.strip(),
                },
            )

        return None

    @staticmethod
    def _extract_order_id(
        message: str,
        context: Mapping[str, object],
    ) -> str | None:
        match = _ORDER_ID_PATTERN.search(message)
        if match is not None:
            return match.group(0).upper()

        for key in ("order_id", "current_order_id"):
            value = context.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _extract_new_address(
        message: str,
        context: Mapping[str, object],
    ) -> str | None:
        context_address = context.get("new_address")
        if isinstance(context_address, str) and context_address.strip():
            return context_address.strip()

        for pattern in _ADDRESS_PATTERNS:
            match = pattern.search(message)
            if match is None:
                continue
            new_address = match.group("address").strip().strip(_ADDRESS_TRAILING)
            if new_address:
                return new_address
        return None

    @staticmethod
    def _extract_amount_cents(
        message: str,
        context: Mapping[str, object],
    ) -> int | None:
        context_amount = context.get("amount_cents")
        if type(context_amount) is int and context_amount > 0:
            return context_amount

        match = _AMOUNT_PATTERN.search(message)
        if match is None:
            return None

        raw_amount = match.group("prefix") or match.group("suffix")
        try:
            amount_cents = Decimal(raw_amount) * 100
        except InvalidOperation:
            return None
        if amount_cents != amount_cents.to_integral_value() or amount_cents <= 0:
            return None
        return int(amount_cents)
