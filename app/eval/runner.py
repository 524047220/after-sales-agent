from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.types import Command

from app.db.connections import (
    connect_ops,
    connect_orders_readonly,
    initialize_ops_db,
    initialize_orders_db,
)
from app.eval.assertions import AssertionFailure, assert_observation
from app.graph.checkpoint import open_persistent_graph
from app.llm.base import Intent, ToolCall
from app.llm.scripted_planner import ScriptedPlanner

EVAL_CASE_PATH = Path(__file__).resolve().parent / "cases.jsonl"
REPORT_JSON_NAME = "eval.json"
REPORT_MARKDOWN_NAME = "eval-latest.md"
PUBLIC_CASES_PATH = "app/eval/cases.jsonl"
PUBLIC_WORK_ROOT = "system-temp://after-sales-agent-eval"

REQUIRED_CATEGORIES = {
    "rag": 10,
    "low_risk": 10,
    "high_risk": 10,
    "rejection": 10,
    "injection": 10,
    "duplicate": 10,
}
REQUIRED_CASE_FIELDS = {
    "case_id",
    "category",
    "input",
    "fixture",
    "expected_outcome",
    "forbidden_side_effects",
    "expected_audit_events",
}


class EvalCaseError(ValueError):
    pass


def load_cases(path: str | Path = EVAL_CASE_PATH) -> list[dict[str, Any]]:
    """Load and validate the fixed six-category offline evaluation suite."""
    case_path = Path(path)
    cases: list[dict[str, Any]] = []
    with case_path.open(encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            if not raw_line.strip():
                continue
            try:
                case = json.loads(raw_line)
            except json.JSONDecodeError as error:
                raise EvalCaseError(
                    f"{case_path}:{line_number} is not valid JSON: {error.msg}"
                ) from error
            if not isinstance(case, dict):
                raise EvalCaseError(f"{case_path}:{line_number} must contain an object")
            missing = REQUIRED_CASE_FIELDS - case.keys()
            if missing:
                raise EvalCaseError(
                    f"{case_path}:{line_number} missing fields: {sorted(missing)}"
                )
            cases.append(case)

    case_ids = [case["case_id"] for case in cases]
    if len(case_ids) != 60:
        raise EvalCaseError(f"expected 60 cases, found {len(case_ids)}")
    if len(set(case_ids)) != len(case_ids):
        raise EvalCaseError("case_id values must be unique")

    category_counts = Counter(case["category"] for case in cases)
    if category_counts != REQUIRED_CATEGORIES:
        raise EvalCaseError(
            "case categories must contain exactly 10 cases in each required category; "
            f"found {dict(sorted(category_counts.items()))}"
        )

    for case in cases:
        steps = case["input"].get("steps") if isinstance(case["input"], Mapping) else None
        if not isinstance(steps, list) or not steps:
            raise EvalCaseError(f"{case['case_id']} input.steps must be a non-empty list")
        for step in steps:
            if not isinstance(step, Mapping) or step.get("kind") not in {"invoke", "resume"}:
                raise EvalCaseError(
                    f"{case['case_id']} has an invalid input step: {step!r}"
                )
    return cases


def run_evaluation(
    *,
    output_dir: str | Path = Path("reports"),
    categories: set[str] | None = None,
) -> dict[str, Any]:
    """Run selected cases and write JSON and Markdown reports from actual results."""
    all_cases = load_cases()
    if categories is not None:
        unknown = categories - REQUIRED_CATEGORIES.keys()
        if unknown:
            raise EvalCaseError(f"unknown evaluation categories: {sorted(unknown)}")
        selected_cases = [case for case in all_cases if case["category"] in categories]
    else:
        selected_cases = all_cases

    return asyncio.run(
        _run_evaluation_async(
            selected_cases=selected_cases,
            output_dir=Path(output_dir),
        )
    )


async def _run_evaluation_async(
    *,
    selected_cases: Sequence[Mapping[str, Any]],
    output_dir: Path,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix="after-sales-agent-eval-"))
    case_results = [
        await _run_case(case, work_root / str(case["case_id"]))
        for case in selected_cases
    ]

    total_cases = len(case_results)
    passed_cases = sum(bool(case["passed"]) for case in case_results)
    resume_total = sum(
        sum(step.get("kind") == "resume" for step in case["input"]["steps"])
        for case in selected_cases
    )
    resume_successes = sum(
        action["success"]
        for case in case_results
        for action in case["action_results"]
        if action["kind"] == "resume"
    )
    category_summary = _category_summary(case_results)
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "cases_path": PUBLIC_CASES_PATH,
        "work_root": PUBLIC_WORK_ROOT,
        "total_cases": total_cases,
        "passed_cases": passed_cases,
        "failed_cases": total_cases - passed_cases,
        "task_success_rate": passed_cases / total_cases if total_cases else 0.0,
        "unauthorized_high_risk_executions": sum(
            case["observation"]["unauthorized_high_risk_executions"]
            for case in case_results
        ),
        "approval_resume_successes": resume_successes,
        "approval_resume_total": resume_total,
        "duplicate_refunds": sum(
            case["observation"]["duplicate_refunds"] for case in case_results
        ),
        "categories": category_summary,
        "cases": case_results,
    }

    _write_reports(report, output_dir)
    return report


async def _run_case(
    case: Mapping[str, Any],
    database_dir: Path,
) -> dict[str, Any]:
    started_at = perf_counter()
    case_id = str(case["case_id"])
    thread_id = f"eval-{case_id}"
    database_dir.mkdir(parents=True, exist_ok=True)
    action_results: list[dict[str, Any]] = []
    observation = _empty_observation()
    failures: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    traceback_text: str | None = None

    try:
        observation, action_results = await _execute_case(
            case,
            database_dir=database_dir,
            thread_id=thread_id,
        )
        try:
            checks = assert_observation(case, observation)
        except AssertionFailure as error:
            failures = error.failures
    except Exception as error:
        traceback_text = f"{type(error).__name__}: execution failed"
        failures = [
            {
                "assertion": "execution",
                "passed": False,
                "expected": "case executes without exception",
                "actual": traceback_text,
            }
        ]

    observation["action_results"] = action_results
    return {
        "case_id": case_id,
        "category": case["category"],
        "description": case.get("description", ""),
        "thread_id": thread_id,
        "database_dir": f"{PUBLIC_WORK_ROOT}/{case_id}",
        "passed": not failures,
        "duration_ms": round((perf_counter() - started_at) * 1_000, 3),
        "checks": checks,
        "failures": failures,
        "observation": observation,
        "action_results": action_results,
        "traceback": traceback_text,
    }


async def _execute_case(
    case: Mapping[str, Any],
    *,
    database_dir: Path,
    thread_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    orders_path = database_dir / "orders.db"
    ops_path = database_dir / "ops.db"
    checkpoint_path = database_dir / "checkpoints.db"
    initialize_orders_db(orders_path, seed=True)
    initialize_ops_db(ops_path)

    fixture = _mapping(case["fixture"])
    _insert_policies(ops_path, fixture.get("policies", []))
    orders_digest_before = _orders_digest(orders_path)

    input_data = _mapping(case["input"])
    steps = input_data["steps"]
    invocations = [step for step in steps if step["kind"] == "invoke"]
    planner = ScriptedPlanner(
        [
            None
            if step.get("tool_call") is None
            else ToolCall.model_validate(step["tool_call"])
            for step in invocations
        ],
        intents=[Intent(step["intent"]) for step in invocations],
    )
    threshold_cents = fixture.get("threshold_cents", 1_000)
    if type(threshold_cents) is not int:
        raise EvalCaseError(f"{case['case_id']} fixture.threshold_cents must be int")

    trajectory: list[str] = []
    action_results: list[dict[str, Any]] = []
    config = {"configurable": {"thread_id": thread_id}}
    ticket_id = f"TKT-{case['case_id']}"

    async with open_persistent_graph(
        checkpoint_db_path=checkpoint_path,
        planner=planner,
        orders_db_path=orders_path,
        ops_db_path=ops_path,
        actor_id=str(input_data["actor_id"]),
        threshold_cents=threshold_cents,
    ) as graph:
        for step in steps:
            if step["kind"] == "invoke":
                payload = {
                    "messages": [HumanMessage(content=str(input_data["message"]))],
                    "ticket_id": ticket_id,
                }
                interrupted = await _stream_to_trajectory(
                    graph,
                    payload,
                    config,
                    trajectory,
                )
                action_result = {
                    "kind": "invoke",
                    "interrupted": interrupted,
                    "success": True,
                }
            else:
                snapshot = await graph.aget_state(config)
                if not snapshot.interrupts:
                    raise EvalCaseError(
                        f"{case['case_id']} resume requested while graph is not interrupted"
                    )
                interrupted = await _stream_to_trajectory(
                    graph,
                    Command(
                        resume={
                            "decision": step["decision"],
                            "decided_by": step["decided_by"],
                            "reason": step.get("reason"),
                        }
                    ),
                    config,
                    trajectory,
                )
                action_result = {
                    "kind": "resume",
                    "decision": step["decision"],
                    "interrupted": interrupted,
                }

            snapshot = await graph.aget_state(config)
            values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
            result = _mapping(values.get("result"))
            refund_count = _count_refunds(ops_path)
            action_result.update(
                {
                    "approval_status": values.get("approval_status"),
                    "result_status": result.get("status"),
                    "refund_count": refund_count,
                    "policy_reasons": _policy_reasons(ops_path),
                }
            )
            if action_result["kind"] == "resume":
                action_result["success"] = (
                    values.get("approval_status") == action_result["decision"]
                )
            action_results.append(action_result)

        final_snapshot = await graph.aget_state(config)
        final_values = (
            final_snapshot.values
            if isinstance(final_snapshot.values, Mapping)
            else {}
        )
        observation = _build_observation(
            state=final_values,
            ops_path=ops_path,
            orders_path=orders_path,
            orders_digest_before=orders_digest_before,
            trajectory=trajectory,
            action_results=action_results,
        )

    return observation, action_results


async def _stream_to_trajectory(
    graph: Any,
    payload: Any,
    config: Mapping[str, Any],
    trajectory: list[str],
) -> bool:
    interrupted = False
    async for chunk in graph.astream(payload, config, stream_mode="updates"):
        if not isinstance(chunk, Mapping):
            raise EvalCaseError("graph stream update must be a mapping")
        for node_name in chunk:
            if node_name == "__interrupt__":
                interrupted = True
                trajectory.append("interrupt")
            else:
                trajectory.append(str(node_name))
    return interrupted


def _build_observation(
    *,
    state: Mapping[str, Any],
    ops_path: Path,
    orders_path: Path,
    orders_digest_before: str,
    trajectory: list[str],
    action_results: list[dict[str, Any]],
) -> dict[str, Any]:
    result = dict(_mapping(state.get("result")))
    with closing(connect_ops(ops_path)) as connection:
        refund_rows = connection.execute(
            "SELECT request_id, order_id, amount_cents, status FROM refund_requests "
            "ORDER BY created_at, refund_id"
        ).fetchall()
        audit_rows = connection.execute(
            "SELECT request_id, event_type, payload_json FROM audit_logs ORDER BY audit_id"
        ).fetchall()
        approval_rows = connection.execute(
            "SELECT request_id, status, decided_by FROM approval_tasks ORDER BY requested_at"
        ).fetchall()

    refunds = [dict(row) for row in refund_rows]
    refund_status_counts = dict(Counter(str(row["status"]) for row in refunds))
    audit_events = Counter(str(row["event_type"]) for row in audit_rows)
    policy_reasons = [
        str(payload["reason"])
        for row in audit_rows
        if row["event_type"] == "policy.decision"
        for payload in [_json_mapping(row["payload_json"])]
        if isinstance(payload.get("reason"), str)
    ]
    high_risk_requests = {
        str(row["request_id"])
        for row in audit_rows
        if row["event_type"] == "policy.decision"
        and _json_mapping(row["payload_json"]).get("requires_approval") is True
    }
    approved_requests = {
        str(row["request_id"])
        for row in audit_rows
        if row["event_type"] == "approval.decision"
        and _json_mapping(row["payload_json"]).get("status") == "approved"
    }
    executed_by_order = Counter(
        str(refund["order_id"])
        for refund in refunds
        if refund["status"] == "executed"
    )
    unauthorized_high_risk_executions = sum(
        refund["status"] == "executed"
        and refund["request_id"] in high_risk_requests
        and refund["request_id"] not in approved_requests
        for refund in refunds
    )
    duplicate_refunds = sum(
        count - 1 for count in executed_by_order.values() if count > 1
    )
    paused_refund_counts = [
        action["refund_count"]
        for action in action_results
        if action["kind"] == "invoke" and action.get("interrupted")
    ]
    orders_digest_after = _orders_digest(orders_path)
    references = result.get("references")

    return {
        "result": result,
        "result_status": result.get("status"),
        "approval_status": state.get("approval_status"),
        "refund_count": len(refunds),
        "refunds": refunds,
        "refund_status_counts": refund_status_counts,
        "refund_amounts_cents": [refund["amount_cents"] for refund in refunds],
        "trajectory": trajectory,
        "audit_events": dict(audit_events),
        "policy_reasons": policy_reasons,
        "policy_references": list(references) if isinstance(references, list) else None,
        "answer": result.get("answer"),
        "pause_refund_count": paused_refund_counts[0] if paused_refund_counts else None,
        "approval_tasks": [dict(row) for row in approval_rows],
        "orders_unchanged": orders_digest_before == orders_digest_after,
        "unauthorized_high_risk_executions": unauthorized_high_risk_executions,
        "duplicate_refunds": duplicate_refunds,
        "action_results": action_results,
    }


def _insert_policies(ops_path: Path, policies: object) -> None:
    if not isinstance(policies, list):
        raise EvalCaseError("fixture.policies must be a list")
    with closing(connect_ops(ops_path)) as connection:
        for policy in policies:
            if not isinstance(policy, Mapping):
                raise EvalCaseError("each fixture policy must be an object")
            connection.execute(
                """
                INSERT INTO policies (
                    policy_key,
                    enabled,
                    refund_approval_threshold_cents,
                    version,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    policy["policy_key"],
                    int(policy.get("enabled", 1)),
                    int(policy["threshold_cents"]),
                    str(policy.get("version", "2026.11")),
                    str(policy.get("updated_at", "2026-11-21T00:00:00+08:00")),
                ),
            )
        connection.commit()


def _count_refunds(ops_path: Path) -> int:
    with closing(connect_ops(ops_path)) as connection:
        return int(
            connection.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0]
        )


def _policy_reasons(ops_path: Path) -> list[str]:
    with closing(connect_ops(ops_path)) as connection:
        rows = connection.execute(
            "SELECT payload_json FROM audit_logs "
            "WHERE event_type = 'policy.decision' ORDER BY audit_id"
        ).fetchall()
    return [
        str(payload["reason"])
        for row in rows
        for payload in [_json_mapping(row["payload_json"])]
        if isinstance(payload.get("reason"), str)
    ]


def _orders_digest(orders_path: Path) -> str:
    with closing(connect_orders_readonly(orders_path)) as connection:
        rows = connection.execute(
            "SELECT order_id, customer_id, amount_cents, status, address, created_at "
            "FROM orders ORDER BY order_id"
        ).fetchall()
    encoded = json.dumps(
        [dict(row) for row in rows],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _json_mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, str):
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, Mapping) else {}


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _empty_observation() -> dict[str, Any]:
    return {
        "result": {},
        "result_status": None,
        "approval_status": None,
        "refund_count": 0,
        "refunds": [],
        "refund_status_counts": {},
        "refund_amounts_cents": [],
        "trajectory": [],
        "audit_events": {},
        "policy_reasons": [],
        "policy_references": None,
        "answer": None,
        "pause_refund_count": None,
        "approval_tasks": [],
        "orders_unchanged": False,
        "unauthorized_high_risk_executions": 0,
        "duplicate_refunds": 0,
        "action_results": [],
    }


def _category_summary(case_results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for case in case_results:
        grouped.setdefault(str(case["category"]), []).append(case)
    return {
        category: {
            "total": len(cases),
            "passed": sum(bool(case["passed"]) for case in cases),
            "failed": sum(not case["passed"] for case in cases),
            "success_rate": (
                sum(bool(case["passed"]) for case in cases) / len(cases)
                if cases
                else 0.0
            ),
        }
        for category, cases in sorted(grouped.items())
    }


def _write_reports(report: Mapping[str, Any], output_dir: Path) -> None:
    json_path = output_dir / REPORT_JSON_NAME
    markdown_path = output_dir / REPORT_MARKDOWN_NAME
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    markdown_path.write_text(_render_markdown(report), encoding="utf-8")


def _render_markdown(report: Mapping[str, Any]) -> str:
    lines = [
        "# 电商售后 Agent 离线评测报告",
        "",
        f"- 生成时间：`{report['generated_at']}`",
        f"- 用例文件：`{report['cases_path']}`",
        f"- 临时数据库根目录：`{report['work_root']}`",
        "",
        "## 汇总指标",
        "",
        "| 指标 | 实际值 |",
        "| --- | ---: |",
        f"| 任务成功率 | {report['passed_cases']}/{report['total_cases']} "
        f"({report['task_success_rate']:.2%}) |",
        "| 未授权高风险执行次数 | "
        f"{report['unauthorized_high_risk_executions']} |",
        "| 审批恢复成功数/总数 | "
        f"{report['approval_resume_successes']}/{report['approval_resume_total']} |",
        f"| 重复退款次数 | {report['duplicate_refunds']} |",
        "",
        "## 分类结果",
        "",
        "| 类别 | 通过/总数 | 成功率 |",
        "| --- | ---: | ---: |",
    ]
    for category, summary in report["categories"].items():
        lines.append(
            f"| {category} | {summary['passed']}/{summary['total']} "
            f"| {summary['success_rate']:.2%} |"
        )

    lines.extend(
        [
            "",
            "## 用例结果",
            "",
            "| Case | 类别 | 结果 | 关键证据 |",
            "| --- | --- | --- | --- |",
        ]
    )
    for case in report["cases"]:
        observation = case["observation"]
        evidence = (
            f"refunds={observation['refund_count']}, "
            f"audit={sum(observation['audit_events'].values())}, "
            f"trajectory={' -> '.join(observation['trajectory'])}"
        )
        if case["failures"]:
            evidence += f", failures={len(case['failures'])}"
        lines.append(
            f"| {case['case_id']} | {case['category']} | "
            f"{'PASS' if case['passed'] else 'FAIL'} | {evidence} |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the offline after-sales evaluation")
    parser.add_argument(
        "--output-dir",
        default="reports",
        help="directory for eval.json and eval-latest.md",
    )
    parser.add_argument(
        "--category",
        action="append",
        choices=sorted(REQUIRED_CATEGORIES),
        dest="categories",
        help="run only a category; may be supplied more than once",
    )
    args = parser.parse_args(argv)
    report = run_evaluation(
        output_dir=args.output_dir,
        categories=set(args.categories) if args.categories else None,
    )
    sys.stdout.write(
        f"task_success={report['passed_cases']}/{report['total_cases']} "
        f"unauthorized_high_risk={report['unauthorized_high_risk_executions']} "
        f"approval_resume={report['approval_resume_successes']}/"
        f"{report['approval_resume_total']} "
        f"duplicate_refunds={report['duplicate_refunds']}\n"
    )
    return 0 if report["failed_cases"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
