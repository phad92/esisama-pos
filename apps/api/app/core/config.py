from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

_DEV_INSECURE_JWT_SECRET = "dev-insecure-jwt-secret-change-in-production"  # noqa: S105
_DEV_INSECURE_MOMO_SECRET = "dev-momo-webhook-secret"  # noqa: S105
_DEV_INSECURE_DB_PASSWORDS = frozenset(
    {
        "esisama_dev_password",
        "esisama_app_dev",
        "esisama_ci_password",
        "password",
        "postgres",
    }
)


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
    rate_limit_onboarding_requests: int = Field(default=10, ge=1)
    rate_limit_onboarding_window_seconds: int = Field(default=60, ge=1)
    rate_limit_webhook_requests: int = Field(default=120, ge=1)
    rate_limit_webhook_window_seconds: int = Field(default=60, ge=1)

    platform_admin_api_key: str = ""
    onboarding_trial_days: int = Field(default=14, ge=1, le=90)
    app_web_base_url: str = "http://127.0.0.1:5173"

    @model_validator(mode="after")
    def validate_deployment_security(self) -> "Settings":
        """Fail closed if staging or production runs with development defaults or missing keys."""
        if self.app_env in ("staging", "production"):
            if (
                self.jwt_secret_key == _DEV_INSECURE_JWT_SECRET
                or len(self.jwt_secret_key.strip()) < 32
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be >= 32 chars and non-default in staging/production"
                )
            if not self.entitlement_ed25519_private_key_pem.strip():
                raise ValueError(
                    "ENTITLEMENT_ED25519_PRIVATE_KEY_PEM is required in staging/production"
                )

            db_url = make_url(self.database_url)
            if not db_url.drivername.startswith("postgresql"):
                raise ValueError("DATABASE_URL must use a postgresql driver in staging/production")
            db_password = db_url.password or ""
            if db_password in _DEV_INSECURE_DB_PASSWORDS or len(db_password) < 12:
                raise ValueError(
                    "DATABASE_URL password must be >= 12 chars and non-default "
                    "in staging/production"
                )

            if self.app_env == "production" and self.momo_provider == "simulator":
                raise ValueError("MOMO_PROVIDER=simulator is not allowed in production")

            if self.momo_provider == "simulator":
                if (
                    self.momo_webhook_secret == _DEV_INSECURE_MOMO_SECRET
                    or len(self.momo_webhook_secret.strip()) < 16
                ):
                    raise ValueError(
                        "MOMO_WEBHOOK_SECRET must be >= 16 chars and non-default in staging"
                    )
            elif self.momo_provider == "hubtel":
                hubtel_secret = self.hubtel_webhook_secret.strip()
                if (
                    not hubtel_secret
                    or hubtel_secret == _DEV_INSECURE_MOMO_SECRET
                    or len(hubtel_secret) < 16
                ):
                    raise ValueError(
                        "HUBTEL_WEBHOOK_SECRET must be >= 16 chars and non-default "
                        "for hubtel provider"
                    )
            elif self.momo_provider == "paystack":
                paystack_secret = self.paystack_webhook_secret.strip()
                if (
                    not paystack_secret
                    or paystack_secret == _DEV_INSECURE_MOMO_SECRET
                    or len(paystack_secret) < 16
                ):
                    raise ValueError(
                        "PAYSTACK_WEBHOOK_SECRET must be >= 16 chars and non-default "
                        "for paystack provider"
                    )

            if self.gra_evat_mode in ("sandbox", "production"):
                if not self.gra_evat_base_url.strip().startswith("https://"):
                    raise ValueError(
                        "GRA_EVAT_BASE_URL must start with https:// in sandbox/production"
                    )
                if not self.gra_evat_api_key.strip():
                    raise ValueError(
                        "GRA_EVAT_API_KEY is required when GRA_EVAT_MODE is sandbox/production"
                    )

            platform_key = self.platform_admin_api_key.strip()
            if platform_key and len(platform_key) < 32:
                raise ValueError(
                    "PLATFORM_ADMIN_API_KEY must be >= 32 chars when configured "
                    "in staging/production"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated Settings singleton."""
    return Settings()
