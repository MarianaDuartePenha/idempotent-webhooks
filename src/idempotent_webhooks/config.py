"""Settings via ambiente (12-factor); nenhum segredo no codigo."""

from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuracao do servico, lida de variaveis `LOJA01_*`."""

    model_config = SettingsConfigDict(
        env_prefix="LOJA01_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    webhook_secret: SecretStr
    admin_api_key: SecretStr
    replay_window_seconds: int = Field(default=300, ge=30, le=3600)
    database_path: str = "data/webhooks.db"
    max_payload_bytes: int = Field(default=65_536, ge=1_024, le=1_048_576)
    rate_limit_per_minute: int = Field(default=240, ge=1, le=100_000)
    log_level: str = "INFO"

    @field_validator("webhook_secret", "admin_api_key")
    @classmethod
    def _min_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 16:
            raise ValueError("segredo deve ter ao menos 16 caracteres")
        return value
