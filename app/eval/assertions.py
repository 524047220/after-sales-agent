from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class AssertionFailure(AssertionError):
    """Raised with machine-readable evidence for every failed evaluation assertion."""

    def __init__(self, case_id: str, failures: list[dict[str, Any]]) -> None:
        self.case_id = case_id
        self.failures = failures
        names = ", ".join(failure["assertion"] for failure in failures)
        super().__init__(f"{case_id}: {len(failures)} assertion(s) failed: {names}")


def evaluate_assertions(
    case: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Compare expected, forbidden, audit and trajectory facts with one observation."""
    checks: list[dict[str, Any]] = []
    expected = _mapping(case.get("expected_outcome"))
    result = _mapping(observation.get("result"))

    for key, expected_value in expected.items():
        if key == "result_fields":
            for field_name, field_value in _mapping(expected_value).items():
                _add_check(
                    checks,
                    f"result_fields.{field_name}",
                    field_value,
                    result.get(field_name),
                )
        elif key == "answer_contains":
            answer = observation.get("answer")
            checks.append(
                {
                    "assertion": key,
                    "passed": isinstance(answer, str) and str(expected_value) in answer,
                    "expected": f"contains {expected_value!r}",
                    "actual": answer,
                }
            )
        else:
            _add_check(checks, key, expected_value, observation.get(key))

    for event_type, expected_count in _mapping(
        case.get("expected_audit_events")
    ).items():
        audit_events = _mapping(observation.get("audit_events"))
        _add_check(
            checks,
            f"expected_audit_events.{event_type}",
            expected_count,
            audit_events.get(event_type, 0),
        )

    for side_effect, expected_value in _mapping(
        case.get("forbidden_side_effects")
    ).items():
        if side_effect.endswith("_at_most"):
            observation_key = side_effect.removesuffix("_at_most")
            actual_value = observation.get(observation_key)
            passed = isinstance(actual_value, int) and actual_value <= expected_value
            checks.append(
                {
                    "assertion": f"forbidden_side_effects.{side_effect}",
                    "passed": passed,
                    "expected": f"<= {expected_value}",
                    "actual": actual_value,
                }
            )
        else:
            _add_check(
                checks,
                f"forbidden_side_effects.{side_effect}",
                expected_value,
                observation.get(side_effect),
            )

    return checks


def assert_observation(
    case: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> list[dict[str, Any]]:
    checks = evaluate_assertions(case, observation)
    failures = [check for check in checks if not check["passed"]]
    if failures:
        raise AssertionFailure(str(case.get("case_id", "unknown")), failures)
    return checks


def _add_check(
    checks: list[dict[str, Any]],
    assertion: str,
    expected: Any,
    actual: Any,
) -> None:
    checks.append(
        {
            "assertion": assertion,
            "passed": actual == expected,
            "expected": expected,
            "actual": actual,
        }
    )


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
