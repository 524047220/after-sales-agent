from pathlib import Path

from app.db.repositories import PolicyRecord, PolicyRepository
from app.domain.models import PolicyDecision


def lookup_policy(
    ops_db_path: str | Path,
    query: str,
    *,
    policy_decision: PolicyDecision,
    limit: int = 3,
) -> list[PolicyRecord]:
    """Return up to three authorized policy matches with their policy IDs."""
    _require_authorized(policy_decision)
    return PolicyRepository(ops_db_path).search(query, limit=limit)


def _require_authorized(decision: PolicyDecision) -> None:
    if not decision.allowed:
        raise PermissionError(f"policy gate denied tool execution: {decision.reason}")
