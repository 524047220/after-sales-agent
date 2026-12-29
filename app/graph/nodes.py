from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from app.db.repositories import (
    AddressChangeRepository,
    OrderRepository,
    PolicyGateRepository,
    PolicyRecord,
    PolicyRepository,
    RefundRepository,
)
from app.domain.approval import ApprovalSnapshot, parse_approval_command, recheck_approval
from app.domain.models import PolicyDecision, RefundStatus
from app.domain.policy import evaluate
from app.domain.state import AgentState, ApprovalStatus
from app.llm.base import Planner, ToolCall
from app.tools.lookup_order import lookup_order
from app.tools.request_refund import request_refund
from app.tools.update_address import update_address


class GraphNodes:
    def __init__(
        self,
        *,
        planner: Planner,
        orders_db_path: str | Path,
        ops_db_path: str | Path,
        actor_id: str,
        threshold_cents: int,
    ) -> None:
        self.planner = planner
        self.orders_db_path = Path(orders_db_path)
        self.ops_db_path = Path(ops_db_path)
        self.actor_id = actor_id
        self.threshold_cents = threshold_cents

    def classify_intent(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        message = _message_text(state)
        intent = self.planner.classify(message)
        return {"intent": intent.value, "error": None}

    def policy_qa(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        return {"pending_tool": None, "policy_decision": None}

    def rag_answer(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        query = _message_text(state)
        policy_repository = PolicyRepository(self.ops_db_path)
        records = policy_repository.search(query)
        if not records:
            records = [
                record
                for record in policy_repository.search("")
                if _policy_matches_query(query, record.policy_id)
            ]
        answer = _format_policy_answer(records)
        return {
            "result": {
                "answer": answer,
                "references": [record.policy_id for record in records],
            },
            "messages": [AIMessage(content=answer)],
        }

    def order_query(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        return self._plan_tool(state, config, allowed_tools={"lookup_order"})

    def refund(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        return self._plan_tool(state, config, allowed_tools={"request_refund"})

    def address_change(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        return self._plan_tool(state, config, allowed_tools={"update_address"})

    def policy_gate(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        pending_tool = state.get("pending_tool")
        tool_call_id = state.get("tool_call_id")
        ticket_id = state.get("ticket_id")
        if not pending_tool or not tool_call_id or not ticket_id:
            raise ValueError("policy_gate requires a pending tool, tool_call_id, and ticket_id")

        tool_args = dict(state.get("tool_args", {}))
        order_id = tool_args.get("order_id")
        order = self._load_order(order_id)

        decision = evaluate(
            pending_tool,
            tool_args,
            order,
            self.actor_id,
            self.threshold_cents,
        )
        current_approval = state.get("approval_status")
        approval_status = _next_approval_status(decision, current_approval)
        approval_snapshot = state.get("approval_snapshot")
        if (
            approval_snapshot is None
            and approval_status == "pending"
            and order is not None
        ):
            approval_snapshot = _build_approval_snapshot(order, tool_args)
        request_id = _request_id(config, tool_call_id)

        PolicyGateRepository(self.ops_db_path).record_decision(
            request_id=request_id,
            thread_id=_thread_id(config),
            tool_call_id=tool_call_id,
            ticket_id=ticket_id,
            tool_name=pending_tool,
            tool_args=tool_args,
            actor_id=self.actor_id,
            decision=decision,
            approval_status=approval_status,
            approval_decided_by=state.get("approval_decided_by"),
            approval_reason=state.get("approval_reason"),
        )
        return {
            "policy_decision": decision,
            "approval_status": approval_status,
            "approval_snapshot": approval_snapshot,
        }

    def approval_node(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        decision = interrupt(
            {
                "ticket_id": state.get("ticket_id"),
                "tool_call_id": state.get("tool_call_id"),
                "tool_name": state.get("pending_tool"),
                "tool_args": state.get("tool_args", {}),
                "policy_decision": (
                    state["policy_decision"].model_dump(mode="json")
                    if state.get("policy_decision") is not None
                    else None
                ),
                "approval_snapshot": (
                    state["approval_snapshot"].model_dump(mode="json")
                    if state.get("approval_snapshot") is not None
                    else None
                ),
            }
        )
        return _approval_update(decision)

    def recheck_policy(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        approval_status = state.get("approval_status")
        if approval_status not in {"approved", "rejected"}:
            raise ValueError("recheck_policy requires a completed human approval")

        pending_tool = state.get("pending_tool")
        tool_call_id = state.get("tool_call_id")
        ticket_id = state.get("ticket_id")
        if not pending_tool or not tool_call_id or not ticket_id:
            raise ValueError("recheck_policy requires a pending tool and ticket context")

        tool_args = dict(state.get("tool_args", {}))
        order = self._load_order(tool_args.get("order_id"))
        decision = evaluate(
            pending_tool,
            tool_args,
            order,
            self.actor_id,
            self.threshold_cents,
        )
        PolicyGateRepository(self.ops_db_path).record_decision(
            request_id=_request_id(config, tool_call_id),
            thread_id=_thread_id(config),
            tool_call_id=tool_call_id,
            ticket_id=ticket_id,
            tool_name=pending_tool,
            tool_args=tool_args,
            actor_id=self.actor_id,
            decision=decision,
            approval_status=approval_status,
            approval_decided_by=state.get("approval_decided_by"),
            approval_reason=state.get("approval_reason"),
        )

        if approval_status == "rejected":
            reason = state.get("approval_reason") or "approval_rejected"
            message = f"人工审批已拒绝：{reason}。"
            return {
                "policy_decision": decision,
                "pending_tool": None,
                "result": {"status": "rejected", "reason": reason, "message": message},
                "messages": [AIMessage(content=message)],
            }

        snapshot = state.get("approval_snapshot")
        recheck = recheck_approval(snapshot, order)
        if recheck.handoff:
            message = "审批期间订单状态或金额发生变化，已转人工处理。"
            return {
                "policy_decision": decision,
                "result": {
                    "status": "handoff",
                    "reason": recheck.reason,
                    "message": message,
                },
                "messages": [AIMessage(content=message)],
            }
        if not decision.allowed:
            message = f"审批后策略重检未通过：{decision.reason}，已转人工处理。"
            return {
                "policy_decision": decision,
                "result": {
                    "status": "handoff",
                    "reason": decision.reason,
                    "message": message,
                },
                "messages": [AIMessage(content=message)],
            }

        return {"policy_decision": decision, "approval_snapshot": snapshot}

    def execute_read(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        policy_decision = _require_policy_decision(state)
        order_id = state.get("tool_args", {}).get("order_id")
        if not isinstance(order_id, str) or not order_id:
            raise ValueError("lookup_order requires order_id")

        order = lookup_order(
            self.orders_db_path,
            self.ops_db_path,
            order_id,
            policy_decision=policy_decision,
        )
        if order is None:
            return {
                "pending_tool": None,
                "result": {"order_id": order_id, "found": False},
                "messages": [AIMessage(content=f"未找到订单 {order_id}。")],
            }

        answer = (
            f"订单 {order.order_id} 当前状态为 {order.status.value}，"
            f"订单金额 {order.amount_cents} 分。"
        )
        return {
            "pending_tool": None,
            "result": {
                "order_id": order.order_id,
                "customer_id": order.customer_id,
                "amount_cents": order.amount_cents,
                "status": order.status.value,
                "address": order.address,
                "active_refund_status": (
                    order.active_refund_status.value
                    if order.active_refund_status is not None
                    else None
                ),
            },
            "messages": [AIMessage(content=answer)],
        }

    def execute_write(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        policy_decision = _require_policy_decision(state)
        pending_tool = state.get("pending_tool")
        tool_call_id = state.get("tool_call_id")
        if not isinstance(tool_call_id, str) or not tool_call_id:
            raise ValueError("execute_write requires a tool_call_id")

        if pending_tool == "request_refund":
            return self._execute_refund(
                state,
                config,
                policy_decision=policy_decision,
                tool_call_id=tool_call_id,
            )
        if pending_tool == "update_address":
            return self._execute_address_change(
                state,
                config,
                policy_decision=policy_decision,
                tool_call_id=tool_call_id,
            )
        raise ValueError("execute_write only supports request_refund and update_address")

    def _execute_refund(
        self,
        state: AgentState,
        config: RunnableConfig,
        *,
        policy_decision: PolicyDecision,
        tool_call_id: str,
    ) -> dict[str, object]:
        tool_args = state.get("tool_args", {})
        order_id = tool_args.get("order_id")
        amount_cents = tool_args.get("amount_cents")
        reason = tool_args.get("reason")
        if (
            not isinstance(order_id, str)
            or not order_id
            or type(amount_cents) is not int
            or not isinstance(reason, str)
            or not reason
        ):
            raise ValueError("request_refund tool arguments are incomplete")

        result = request_refund(
            self.ops_db_path,
            request_id=_request_id(config, tool_call_id),
            thread_id=_thread_id(config),
            tool_call_id=tool_call_id,
            order_id=order_id,
            amount_cents=amount_cents,
            reason=reason,
            policy_decision=policy_decision,
            initial_status=RefundStatus.EXECUTED,
            approval_granted=state.get("approval_status") == "approved",
        )
        return {
            "result": {
                "tool_name": "request_refund",
                "refund_id": result.record.refund_id,
                "request_id": result.record.request_id,
                "order_id": result.record.order_id,
                "amount_cents": result.record.amount_cents,
                "status": result.record.status.value,
                "outcome": result.outcome.value,
            },
            "messages": [
                AIMessage(
                    content=(
                        f"退款 {result.record.amount_cents} 分已执行，"
                        f"退款单号 {result.record.refund_id}。"
                    )
                )
            ],
        }

    def _execute_address_change(
        self,
        state: AgentState,
        config: RunnableConfig,
        *,
        policy_decision: PolicyDecision,
        tool_call_id: str,
    ) -> dict[str, object]:
        tool_args = state.get("tool_args", {})
        order_id = tool_args.get("order_id")
        new_address = tool_args.get("new_address")
        ticket_id = state.get("ticket_id")
        if (
            not isinstance(order_id, str)
            or not order_id
            or not isinstance(new_address, str)
            or not new_address.strip()
        ):
            raise ValueError("update_address tool arguments are incomplete")
        if not isinstance(ticket_id, str) or not ticket_id:
            raise ValueError("update_address requires a ticket_id")

        record = update_address(
            self.orders_db_path,
            self.ops_db_path,
            request_id=_request_id(config, tool_call_id),
            thread_id=_thread_id(config),
            tool_call_id=tool_call_id,
            ticket_id=ticket_id,
            order_id=order_id,
            new_address=new_address,
            policy_decision=policy_decision,
        )
        return {
            "result": {
                "tool_name": "update_address",
                "address_request_id": record.address_request_id,
                "request_id": record.request_id,
                "order_id": record.order_id,
                "new_address": record.new_address,
                "status": "executed",
                "address_request_status": record.status,
                "outcome": record.outcome.value,
            },
            "messages": [
                AIMessage(
                    content=(
                        f"地址修改申请已记录，申请单号 {record.address_request_id}。"
                    )
                )
            ],
        }

    def verify(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        result = dict(state.get("result") or {})
        request_id = result.get("request_id")
        if not isinstance(request_id, str):
            raise ValueError("verify requires a persisted request_id")

        if result.get("tool_name") == "update_address":
            address_request = AddressChangeRepository(
                self.ops_db_path
            ).get_by_request_id(request_id)
            if address_request is None:
                return {
                    "pending_tool": None,
                    "error": "persisted address change not found",
                }
            result.update(
                {
                    "address_request_status": address_request.status,
                    "verified": True,
                }
            )
            return {"pending_tool": None, "result": result}

        record = RefundRepository(self.ops_db_path).get_by_request_id(request_id)
        if record is None:
            return {
                "pending_tool": None,
                "error": "persisted refund not found",
            }

        result.update({"status": record.status.value, "verified": True})
        return {"pending_tool": None, "result": result}

    def denial_node(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        decision = state.get("policy_decision")
        reason = decision.reason if decision is not None else "denied"
        message = f"请求未通过策略门：{reason}。"
        result = dict(state.get("result") or {})
        result.update({"message": message, "reason": reason})
        result.setdefault("status", "denied")
        return {
            "pending_tool": None,
            "result": result,
            "messages": [AIMessage(content=message)],
        }

    def handoff_node(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        result = dict(state.get("result") or {})
        result.setdefault("status", "handoff")
        return {"pending_tool": None, "result": result}

    def clarify_node(self, state: AgentState, config: RunnableConfig) -> dict[str, object]:
        error = state.get("error") or "missing_required_parameters"
        if error == "multiple_tool_calls":
            message = "每轮最多只能有一个工具调用，本次请求已拒绝。"
        else:
            message = "当前请求缺少必要参数，请补充订单号或退款金额。"
        return {
            "pending_tool": None,
            "result": {"message": message},
            "messages": [AIMessage(content=message)],
        }

    def _plan_tool(
        self,
        state: AgentState,
        config: RunnableConfig,
        *,
        allowed_tools: set[str],
    ) -> dict[str, object]:
        if state.get("pending_tool") is not None:
            return {
                "error": "multiple_tool_calls",
                "result": {"message": "每轮最多只能有一个工具调用。"},
            }

        proposal = self.planner.plan(_message_text(state), {})
        if isinstance(proposal, (list, tuple)):
            return {
                "pending_tool": None,
                "error": "multiple_tool_calls",
                "result": {"message": "每轮最多只能有一个工具调用。"},
            }
        if proposal is None:
            return {
                "pending_tool": None,
                "error": "missing_required_parameters",
            }
        if not isinstance(proposal, ToolCall) or proposal.tool_name not in allowed_tools:
            return {
                "pending_tool": None,
                "error": "invalid_tool_proposal",
                "result": {"message": "工具提议不符合当前意图。"},
            }

        return {
            "pending_tool": proposal.tool_name,
            "tool_args": dict(proposal.arguments),
            "tool_call_id": f"call-{uuid4().hex}",
            "error": None,
        }

    def _load_order(self, order_id: object):
        order = (
            OrderRepository(self.orders_db_path).get_order(order_id)
            if isinstance(order_id, str) and order_id
            else None
        )
        if order is None:
            return None
        active_refund = RefundRepository(self.ops_db_path).get_active_by_order_id(
            order.order_id
        )
        if active_refund is None:
            return order
        return order.model_copy(update={"active_refund_status": active_refund.status})


def _message_text(state: AgentState) -> str:
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            if isinstance(message.content, str):
                return message.content
            return str(message.content)
    raise ValueError("graph input must contain a human message")


def _format_policy_answer(records: list[PolicyRecord]) -> str:
    if not records:
        return "未检索到匹配的售后政策，请补充更具体的政策问题。"

    summaries = [
        (
            f"{record.policy_id}（版本 {record.version}）：退款金额超过 "
            f"{record.refund_approval_threshold_cents} 分需要人工审批。"
        )
        for record in records
    ]
    return "根据售后政策检索结果：" + "".join(summaries)


def _policy_matches_query(query: str, policy_id: str) -> bool:
    normalized_query = query.casefold()
    normalized_policy = policy_id.casefold()
    query_fragments = {
        normalized_query[index : index + 2] for index in range(len(normalized_query) - 1)
    }
    policy_fragments = {
        normalized_policy[index : index + 2] for index in range(len(normalized_policy) - 1)
    }
    return bool(query_fragments & policy_fragments)


def _next_approval_status(
    decision: PolicyDecision,
    current: ApprovalStatus | None,
) -> ApprovalStatus:
    if decision.allowed and decision.requires_approval:
        if current in {"approved", "rejected"}:
            return current
        return "pending"
    if current in {"approved", "rejected"}:
        return current
    return "not_required"


def _approval_update(decision: object) -> dict[str, object]:
    command = parse_approval_command(decision)
    if command is not None:
        return {
            "approval_status": command.decision,
            "approval_decided_by": command.decided_by,
            "approval_reason": command.reason,
            "error": None,
        }

    decided_by = decision.get("decided_by") if isinstance(decision, Mapping) else None
    return {
        "approval_status": "rejected",
        "approval_decided_by": decided_by if isinstance(decided_by, str) else "unknown",
        "approval_reason": "invalid approval decision",
        "error": "invalid_approval_decision",
    }


def _build_approval_snapshot(order, tool_args: Mapping[str, object]) -> ApprovalSnapshot | None:
    requested_amount_cents = tool_args.get("amount_cents")
    if type(requested_amount_cents) is not int or requested_amount_cents <= 0:
        return None
    return ApprovalSnapshot.from_order(order, requested_amount_cents)


def _require_policy_decision(state: AgentState) -> PolicyDecision:
    decision = state.get("policy_decision")
    if decision is None:
        raise PermissionError("tool execution requires a policy decision")
    return decision


def _thread_id(config: RunnableConfig) -> str:
    value = config.get("configurable", {}).get("thread_id")
    if not isinstance(value, str) or not value:
        raise ValueError("graph invocation requires configurable.thread_id")
    return value


def _request_id(config: RunnableConfig, tool_call_id: str) -> str:
    return f"{_thread_id(config)}:{tool_call_id}"
