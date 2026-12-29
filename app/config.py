from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "local"
    orders_db_path: Path
    ops_db_path: Path
    checkpoint_db_path: Path
    refund_approval_threshold_cents: int = Field(default=50_000, ge=0)
    log_level: str = "INFO"
    approver_token: SecretStr | None = None
    planner_mode: Literal["rule", "openai"] = "rule"
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_timeout_seconds: float = Field(default=3.0, gt=0)
