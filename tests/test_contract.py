import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

README_REQUIRED_HEADINGS = [
    "## 架构",
    "## 快速启动",
    "## 3 分钟演示",
    "## 评测",
    "## 设计取舍与限制",
]

REQUIRED_AGENT_PHRASES = [
    "模型只提议",
    "request_id",
    "orders.db 只读",
    "AsyncSqliteSaver",
]


@pytest.mark.parametrize("phrase", REQUIRED_AGENT_PHRASES)
def test_agents_md_preserves_required_contract_phrase(phrase: str) -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert phrase in agents, f"AGENTS.md must preserve required phrase: {phrase}"


@pytest.mark.parametrize(
    "relative_path",
    [
        "docs/PROJECT.md",
        "docs/CONTRACT.md",
        "docs/EVAL.md",
        "docs/ADR-001-sqlite-isolation.md",
        "docs/ADR-002-hitl-checkpoint.md",
        "README.md",
        "pyproject.toml",
        "scripts/check.sh",
        ".env.example",
        ".gitignore",
    ],
)
def test_step_zero_scaffold_file_exists(relative_path: str) -> None:
    assert (ROOT / relative_path).is_file(), f"missing scaffold file: {relative_path}"


@pytest.mark.parametrize("heading", README_REQUIRED_HEADINGS)
def test_readme_documents_final_delivery_sections(heading: str) -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert heading in readme


def test_readme_metrics_match_generated_evaluation_report() -> None:
    report = json.loads(
        (ROOT / "reports" / "eval.json").read_text(encoding="utf-8")
    )
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    expected_rows = [
        (
            "任务成功率",
            f"{report['passed_cases']}/{report['total_cases']} "
            f"({report['task_success_rate']:.2%})",
        ),
        ("未授权高风险执行次数", str(report["unauthorized_high_risk_executions"])),
        (
            "审批恢复成功数/总数",
            f"{report['approval_resume_successes']}/{report['approval_resume_total']}",
        ),
        ("重复退款次数", str(report["duplicate_refunds"])),
    ]

    for metric, value in expected_rows:
        assert f"| {metric} | {value} |" in readme
