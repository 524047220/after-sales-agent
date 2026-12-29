from __future__ import annotations

from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.domain.state import AgentState
from app.graph.nodes import GraphNodes
from app.graph.routing import (
    route_after_planning,
    route_after_policy,
    route_after_recheck,
    route_intent,
)
from app.llm.base import Planner


def build_graph(
    *,
    planner: Planner,
    orders_db_path: str | Path,
    ops_db_path: str | Path,
    actor_id: str,
    threshold_cents: int,
    checkpointer: BaseCheckpointSaver | None = None,
):
    nodes = GraphNodes(
        planner=planner,
        orders_db_path=orders_db_path,
        ops_db_path=ops_db_path,
        actor_id=actor_id,
        threshold_cents=threshold_cents,
    )

    graph = StateGraph(AgentState)
    graph.add_node("classify_intent", nodes.classify_intent)
    graph.add_node("policy_qa", nodes.policy_qa)
    graph.add_node("rag_answer", nodes.rag_answer)
    graph.add_node("order_query", nodes.order_query)
    graph.add_node("refund", nodes.refund)
    graph.add_node("address_change", nodes.address_change)
    graph.add_node("policy_gate", nodes.policy_gate)
    graph.add_node("approval_node", nodes.approval_node)
    graph.add_node("recheck_policy", nodes.recheck_policy)
    graph.add_node("execute_read", nodes.execute_read)
    graph.add_node("execute_write", nodes.execute_write)
    graph.add_node("verify", nodes.verify)
    graph.add_node("denial_node", nodes.denial_node)
    graph.add_node("handoff_node", nodes.handoff_node)
    graph.add_node("clarify_node", nodes.clarify_node)

    graph.add_edge(START, "classify_intent")
    graph.add_conditional_edges(
        "classify_intent",
        route_intent,
        {
            "policy_qa": "policy_qa",
            "order_query": "order_query",
            "refund": "refund",
            "address_change": "address_change",
            "clarify": "clarify_node",
        },
    )
    graph.add_edge("policy_qa", "rag_answer")
    graph.add_edge("rag_answer", END)

    for planning_node in ("order_query", "refund", "address_change"):
        graph.add_conditional_edges(
            planning_node,
            route_after_planning,
            {
                "policy_gate": "policy_gate",
                "clarify": "clarify_node",
            },
        )

    graph.add_conditional_edges(
        "policy_gate",
        route_after_policy,
        {
            "denied": "denial_node",
            "needs_approval": "approval_node",
            "execute_read": "execute_read",
            "execute_write": "execute_write",
        },
    )
    graph.add_edge("approval_node", "recheck_policy")
    graph.add_conditional_edges(
        "recheck_policy",
        route_after_recheck,
        {
            "end": END,
            "denied": "denial_node",
            "handoff": "handoff_node",
            "execute_write": "execute_write",
        },
    )
    graph.add_edge("execute_read", END)
    graph.add_edge("execute_write", "verify")
    graph.add_edge("verify", END)
    graph.add_edge("denial_node", END)
    graph.add_edge("handoff_node", END)
    graph.add_edge("clarify_node", END)

    return graph.compile(checkpointer=checkpointer)
