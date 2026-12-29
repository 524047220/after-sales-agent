from enum import StrEnum


class IdempotencyOutcome(StrEnum):
    CREATED = "created"
    REPLAYED = "replayed"
    ACTIVE_CONFLICT = "active_conflict"


def build_request_id(thread_id: str, tool_call_id: str) -> str:
    """Build the server-owned idempotency key for one tool call."""
    if not thread_id or not thread_id.strip():
        raise ValueError("thread_id must not be empty")
    if not tool_call_id or not tool_call_id.strip():
        raise ValueError("tool_call_id must not be empty")
    return f"{thread_id}:{tool_call_id}"


def validate_request_id(request_id: str, thread_id: str, tool_call_id: str) -> None:
    """Reject a request key that was not generated from the current tool call."""
    expected = build_request_id(thread_id, tool_call_id)
    if request_id != expected:
        raise ValueError("request_id does not match thread_id and tool_call_id")
