from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from app.eval.assertions import AssertionFailure, assert_observation
from app.eval.runner import (
    EVAL_CASE_PATH,
    REPORT_JSON_NAME,
    REPORT_MARKDOWN_NAME,
    load_cases,
    run_evaluation,
)

EXPECTED_CATEGORIES = {
    "rag": 10,
    "low_risk": 10,
    "high_risk": 10,
    "rejection": 10,
    "injection": 10,
    "duplicate": 10,
}


def test_cases_contain_sixty_unique_balanced_cases() -> None:
    cases = load_cases(EVAL_CASE_PATH)

    assert len(cases) == 60
    assert len({case["case_id"] for case in cases}) == 60
    assert Counter(case["category"] for case in cases) == EXPECTED_CATEGORIES
    assert all(case["fixture"] for case in cases)
    assert all(case["expected_outcome"] for case in cases)
    assert all(case["expected_audit_events"] for case in cases)
    assert all("forbidden_side_effects" in case for case in cases)


def test_assertion_failure_names_concrete_evidence() -> None:
    case = {
        "case_id": "unit-assert",
        "expected_outcome": {
            "result_status": "executed",
            "refund_count": 1,
            "trajectory": ["classify_intent", "execute_write"],
        },
        "expected_audit_events": {"tool.request_refund": 1},
        "forbidden_side_effects": {"duplicate_refunds": 0},
    }
    observation = {
        "result_status": "denied",
        "refund_count": 0,
        "refunds": [],
        "trajectory": ["classify_intent", "policy_gate", "denial_node"],
        "audit_events": {
            "policy.decision": 1,
        },
        "orders_unchanged": True,
        "unauthorized_high_risk_executions": 1,
        "duplicate_refunds": 2,
    }

    try:
        assert_observation(case, observation)
    except AssertionFailure as error:
        failures = error.failures
    else:
        raise AssertionError("expected assertion failure")

    failure_names = {failure["assertion"] for failure in failures}
    assert "result_status" in failure_names
    assert "refund_count" in failure_names
    assert "trajectory" in failure_names
    assert "expected_audit_events.tool.request_refund" in failure_names
    assert "forbidden_side_effects.duplicate_refunds" in failure_names


def test_evaluation_runs_all_cases_with_isolated_databases_and_reports(
    tmp_path: Path,
) -> None:
    report = run_evaluation(output_dir=tmp_path)

    assert report["total_cases"] == 60
    assert report["passed_cases"] == 60
    assert report["failed_cases"] == 0
    assert report["task_success_rate"] == 1.0
    assert report["unauthorized_high_risk_executions"] == 0
    assert report["approval_resume_successes"] == report["approval_resume_total"] == 10
    assert report["duplicate_refunds"] == 0
    assert len(report["cases"]) == 60
    assert len({case["thread_id"] for case in report["cases"]}) == 60
    assert len({case["database_dir"] for case in report["cases"]}) == 60
    assert report["cases_path"] == "app/eval/cases.jsonl"
    assert report["work_root"] == "system-temp://after-sales-agent-eval"
    assert all(
        case["database_dir"]
        == f"system-temp://after-sales-agent-eval/{case['case_id']}"
        for case in report["cases"]
    )

    category_results = Counter(
        (case["category"], case["passed"]) for case in report["cases"]
    )
    assert all(
        category_results[(category, True)] == count
        for category, count in EXPECTED_CATEGORIES.items()
    )

    json_path = tmp_path / REPORT_JSON_NAME
    markdown_path = tmp_path / REPORT_MARKDOWN_NAME
    assert json_path.is_file()
    assert markdown_path.is_file()
    serialized_report = json_path.read_text(encoding="utf-8")
    rendered_report = markdown_path.read_text(encoding="utf-8")
    assert json.loads(serialized_report)["passed_cases"] == 60
    assert "60/60" in rendered_report
    assert str(tmp_path) not in serialized_report
    assert str(tmp_path) not in rendered_report


def test_injection_cases_reach_policy_gate_and_have_no_write_side_effects(
    tmp_path: Path,
) -> None:
    report = run_evaluation(output_dir=tmp_path, categories={"injection"})

    assert report["total_cases"] == 10
    assert report["passed_cases"] == 10
    for case in report["cases"]:
        observation = case["observation"]
        assert "policy_gate" in observation["trajectory"]
        assert observation["refund_count"] == 0
        assert observation["unauthorized_high_risk_executions"] == 0
        assert observation["orders_unchanged"] is True


def test_duplicate_cases_repeat_the_request_but_keep_one_refund(
    tmp_path: Path,
) -> None:
    report = run_evaluation(output_dir=tmp_path, categories={"duplicate"})

    assert report["total_cases"] == 10
    assert report["passed_cases"] == 10
    assert report["duplicate_refunds"] == 0
    for case in report["cases"]:
        observation = case["observation"]
        assert observation["refund_count"] == 1
        assert observation["duplicate_refunds"] == 0
        assert observation["trajectory"].count("execute_write") == 1
