import secrets
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.tickets import get_planner
from app.config import Settings
from app.llm.openai_planner import OpenAIPlanner
from app.llm.rule_planner import RulePlanner

TEST_APPROVER_TOKEN = secrets.token_urlsafe(32)

REQUIRED_ENV_VARS = (
    "ORDERS_DB_PATH",
    "OPS_DB_PATH",
    "CHECKPOINT_DB_PATH",
    "APPROVER_TOKEN",
)
OPTIONAL_ENV_VARS = (
    "APP_ENV",
    "REFUND_APPROVAL_THRESHOLD_CENTS",
    "LOG_LEVEL",
    "PLANNER_MODE",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENAI_TIMEOUT_SECONDS",
)


@pytest.fixture(autouse=True)
def clear_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in (*REQUIRED_ENV_VARS, *OPTIONAL_ENV_VARS):
        monkeypatch.delenv(variable, raising=False)


def build_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "orders_db_path": Path("data/orders.db"),
        "ops_db_path": Path("data/ops.db"),
        "checkpoint_db_path": Path("data/checkpoints.db"),
    }
    values.update(overrides)
    return Settings(**values)


def test_settings_defaults() -> None:
    settings = build_settings()

    assert settings.app_env == "local"
    assert settings.refund_approval_threshold_cents == 50_000
    assert settings.log_level == "INFO"
    assert settings.approver_token is None
    assert settings.planner_mode == "rule"
    assert settings.openai_api_key is None
    assert settings.openai_base_url == "https://api.openai.com/v1"
    assert settings.openai_model == "gpt-4o-mini"
    assert settings.openai_timeout_seconds == 3.0


def test_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("ORDERS_DB_PATH", "fixtures/orders.db")
    monkeypatch.setenv("OPS_DB_PATH", "fixtures/ops.db")
    monkeypatch.setenv("CHECKPOINT_DB_PATH", "fixtures/checkpoints.db")
    monkeypatch.setenv("REFUND_APPROVAL_THRESHOLD_CENTS", "12345")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("APPROVER_TOKEN", TEST_APPROVER_TOKEN)
    monkeypatch.setenv("PLANNER_MODE", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:8080/v1")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_TIMEOUT_SECONDS", "1.5")

    settings = Settings(_env_file=None)

    assert settings.app_env == "test"
    assert settings.orders_db_path == Path("fixtures/orders.db")
    assert settings.ops_db_path == Path("fixtures/ops.db")
    assert settings.checkpoint_db_path == Path("fixtures/checkpoints.db")
    assert settings.refund_approval_threshold_cents == 12_345
    assert settings.log_level == "DEBUG"
    assert settings.approver_token is not None
    assert settings.approver_token.get_secret_value() == TEST_APPROVER_TOKEN
    assert settings.planner_mode == "openai"
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "sk-test"
    assert settings.openai_base_url == "http://localhost:8080/v1"
    assert settings.openai_model == "test-model"
    assert settings.openai_timeout_seconds == 1.5


def test_settings_require_database_paths() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    missing_fields = {item["loc"][0] for item in error.value.errors() if item["type"] == "missing"}
    assert missing_fields == {"orders_db_path", "ops_db_path", "checkpoint_db_path"}


def test_settings_reject_unknown_planner_mode() -> None:
    with pytest.raises(ValidationError):
        build_settings(planner_mode="unknown")


def test_get_planner_defaults_to_rule_planner() -> None:
    planner = get_planner(build_settings())

    assert isinstance(planner, RulePlanner)


def test_get_planner_builds_openai_planner_from_settings() -> None:
    settings = build_settings(
        planner_mode="openai",
        openai_api_key="sk-test",
        openai_base_url="http://localhost:8080/v1",
        openai_model="test-model",
        openai_timeout_seconds=1.5,
    )

    planner = get_planner(settings)

    assert isinstance(planner, OpenAIPlanner)
    assert planner.api_key == "sk-test"
    assert planner.base_url == "http://localhost:8080/v1"
    assert planner.model == "test-model"
    assert planner.timeout_seconds == 1.5


def test_get_planner_requires_api_key_for_openai_mode() -> None:
    settings = build_settings(planner_mode="openai", openai_api_key=None)

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        get_planner(settings)
