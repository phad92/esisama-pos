from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_INSECURE_JWT_SECRET = "dev-insecure-jwt-secret-change-in-production"  # noqa: S105
_DEV_INSECURE_MOMO_SECRET = "dev-momo-webhook-secret"  # noqa: S105


class Settings(BaseSettings):
    """Application settings validated at startup."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Esisama POS API"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://esisama:esisama_dev_password@127.0.0.1:5432/esisama"
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=10, ge=0, le=100)

    jwt_secret_key: str = _DEV_INSECURE_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_access_ttl_minutes: int = Field(default=15, ge=1, le=120)
    refresh_token_ttl_days: int = Field(default=30, ge=1, le=90)

    entitlement_key_id: str = "esisama-entitlement-ed25519-v1"
    entitlement_ed25519_private_key_pem: str = ""
    entitlement_ed25519_public_key_pem: str = ""
    entitlement_offline_grace_hours: int = Field(default=168, ge=1, le=720)

    gra_evat_mode: Literal["mock", "sandbox", "production"] = "mock"
    gra_evat_base_url: str = ""
    gra_evat_api_key: str = ""

    momo_provider: Literal["simulator", "hubtel", "paystack"] = "simulator"
    momo_webhook_secret: str = _DEV_INSECURE_MOMO_SECRET
    hubtel_webhook_secret: str = ""
    paystack_webhook_secret: str = ""

    min_supported_client_version: str = "1.0.0"
    latest_client_version: str = "1.0.0"
    client_release_channel: Literal["pilot", "stable"] = "pilot"

    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:4173",
        ]
    )

    rate_limit_auth_requests: int = Field(default=20, ge=1)
    rate_limit_auth_window_seconds: int = Field(default=60, ge=1)
    rate_limit_webhook_requests: int = Field(default=120, ge=1)
    rate_limit_webhook_window_seconds: int = Field(default=60, ge=1)

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Fail closed if production runs with development defaults or missing keys."""
        if self.app_env == "production":
            if self.jwt_secret_key == _DEV_INSECURE_JWT_SECRET or len(self.jwt_secret_key) < 32:
                raise ValueError("JWT_SECRET_KEY must be >= 32 chars and non-default in production")
            if not self.entitlement_ed25519_private_key_pem.strip():
                raise ValueError("ENTITLEMENT_ED25519_PRIVATE_KEY_PEM is required in production")
            if self.momo_webhook_secret == _DEV_INSECURE_MOMO_SECRET:
                raise ValueError("MOMO_WEBHOOK_SECRET must be changed in production")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated Settings singleton."""
    return Settings()
