from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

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
    platform_admin_api_key_previous: str = ""
    onboarding_trial_days: int = Field(default=14, ge=1, le=90)
    onboarding_terminal_sync_max_age_hours: int = Field(default=24, ge=1, le=720)
    app_web_base_url: str = "http://127.0.0.1:5173"

    email_provider: Literal["memory", "smtp", "resend", "postmark"] = "memory"
    email_from_address: str = "no-reply@esisama.local"
    email_from_name: str = "Esisama POS"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    email_api_key: str = ""
    email_api_base_url: str = ""
    email_outbox_poll_interval_seconds: float = Field(default=5.0, ge=0.1, le=300.0)
    email_outbox_worker_enabled: bool = True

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
            platform_prev_key = self.platform_admin_api_key_previous.strip()
            if platform_prev_key and len(platform_prev_key) < 32:
                raise ValueError(
                    "PLATFORM_ADMIN_API_KEY_PREVIOUS must be >= 32 chars when configured "
                    "in staging/production"
                )

            if self.email_provider == "memory":
                raise ValueError("EMAIL_PROVIDER=memory is not allowed in staging/production")

            email_from = self.email_from_address.strip()
            if not email_from or "@" not in email_from or email_from.lower().endswith(".local"):
                raise ValueError(
                    "EMAIL_FROM_ADDRESS must be a valid non-.local email address "
                    "in staging/production"
                )

            if self.email_provider == "smtp":
                if not self.smtp_host.strip():
                    raise ValueError(
                        "SMTP_HOST is required when EMAIL_PROVIDER=smtp in staging/production"
                    )
                if self.smtp_use_tls and self.smtp_use_ssl:
                    raise ValueError("SMTP_USE_TLS and SMTP_USE_SSL cannot both be enabled")
                if bool(self.smtp_username.strip()) != bool(self.smtp_password.strip()):
                    raise ValueError(
                        "SMTP_USERNAME and SMTP_PASSWORD must both be set when SMTP auth is used"
                    )
                if self.app_env == "production" and (
                    not self.smtp_username.strip() or not self.smtp_password.strip()
                ):
                    raise ValueError(
                        "SMTP_USERNAME and SMTP_PASSWORD are required when EMAIL_PROVIDER=smtp "
                        "in production"
                    )
            elif self.email_provider in ("resend", "postmark"):
                if not self.email_api_key.strip():
                    raise ValueError(
                        "EMAIL_API_KEY is required when EMAIL_PROVIDER is resend/postmark"
                    )
                api_base = self.email_api_base_url.strip()
                if api_base:
                    parsed_api = urlparse(api_base)
                    api_host = (parsed_api.hostname or "").lower()
                    if (
                        not api_base.startswith("https://")
                        or not api_host
                        or api_host in ("localhost", "127.0.0.1")
                        or api_host.endswith(".local")
                    ):
                        raise ValueError(
                            "EMAIL_API_BASE_URL must start with https:// and must not use "
                            ".local, localhost, or 127.0.0.1 in staging/production"
                        )

            web_url = self.app_web_base_url.strip()
            parsed_web = urlparse(web_url)
            web_host = (parsed_web.hostname or "").lower()
            if (
                not web_url.startswith("https://")
                or not web_host
                or web_host in ("localhost", "127.0.0.1")
                or web_host.endswith(".local")
                or ".local" in web_url.lower()
            ):
                raise ValueError(
                    "APP_WEB_BASE_URL must start with https:// and must not contain "
                    ".local, localhost, or 127.0.0.1 in staging/production"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated Settings singleton."""
    return Settings()
