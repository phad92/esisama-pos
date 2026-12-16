import pytest
from app.core.config import Settings
from app.core.errors import RateLimitError
from app.core.middleware import SlidingWindowRateLimiter
from app.modules.payments.providers import (
    HubtelPaymentProvider,
    PaystackPaymentProvider,
    get_payment_provider,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError


def _sample_ed25519_private_pem() -> str:
    priv = Ed25519PrivateKey.generate()
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def _valid_staging_kwargs() -> dict[str, str]:
    return {
        "app_env": "staging",
        "database_url": "postgresql+psycopg://esisama_app:StrongStagingDbPass#2026@postgres:5432/esisama_staging",
        "jwt_secret_key": "S" * 40,
        "entitlement_ed25519_private_key_pem": _sample_ed25519_private_pem(),
        "momo_provider": "simulator",
        "momo_webhook_secret": "StagingMoMoWebhook#2026",
        "gra_evat_mode": "mock",
    }


def test_staging_accepts_hardened_settings() -> None:
    cfg = Settings(**_valid_staging_kwargs())  # type: ignore[arg-type]
    assert cfg.app_env == "staging"


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_deployment_rejects_dev_secrets_and_db_passwords(env_name: str) -> None:
    base = _valid_staging_kwargs()
    base["app_env"] = env_name
    if env_name == "production":
        base["momo_provider"] = "hubtel"
        base["hubtel_webhook_secret"] = "HubtelLiveSecret#2026"

    # Dev JWT secret rejected
    bad_jwt = {**base, "jwt_secret_key": "dev-insecure-jwt-secret-change-in-production"}
    with pytest.raises(ValidationError):
        Settings(**bad_jwt)  # type: ignore[arg-type]

    # Missing Ed25519 key rejected
    bad_key = {**base, "entitlement_ed25519_private_key_pem": "  "}
    with pytest.raises(ValidationError):
        Settings(**bad_key)  # type: ignore[arg-type]

    # Dev DB password rejected
    bad_db = {
        **base,
        "database_url": "postgresql+psycopg://esisama_app:esisama_app_dev@postgres:5432/esisama",
    }
    with pytest.raises(ValidationError):
        Settings(**bad_db)  # type: ignore[arg-type]

    # Short DB password rejected
    short_db = {
        **base,
        "database_url": "postgresql+psycopg://esisama_app:shortpass@postgres:5432/esisama",
    }
    with pytest.raises(ValidationError):
        Settings(**short_db)  # type: ignore[arg-type]


def test_production_rejects_simulator_and_requires_provider_webhook_secret() -> None:
    base = _valid_staging_kwargs()
    base["app_env"] = "production"
    with pytest.raises(ValidationError):
        Settings(**base)  # type: ignore[arg-type]

    missing_hubtel = {**base, "momo_provider": "hubtel", "hubtel_webhook_secret": ""}
    with pytest.raises(ValidationError):
        Settings(**missing_hubtel)  # type: ignore[arg-type]

    missing_paystack = {**base, "momo_provider": "paystack", "paystack_webhook_secret": "short"}
    with pytest.raises(ValidationError):
        Settings(**missing_paystack)  # type: ignore[arg-type]

    valid_prod = {
        **base,
        "momo_provider": "paystack",
        "paystack_webhook_secret": "PaystackWebhookSecret#2026",
    }
    cfg = Settings(**valid_prod)  # type: ignore[arg-type]
    provider = get_payment_provider("paystack", cfg)
    assert isinstance(provider, PaystackPaymentProvider)
    assert provider._secret == "PaystackWebhookSecret#2026"

    # Explicit Hubtel provider check without fallback to momo_webhook_secret in staging/production
    hubtel_cfg = Settings(
        **{
            **base,
            "momo_provider": "hubtel",
            "hubtel_webhook_secret": "HubtelWebhookSecret#2026",
        }  # type: ignore[arg-type]
    )
    hubtel_provider = get_payment_provider("hubtel", hubtel_cfg)
    assert isinstance(hubtel_provider, HubtelPaymentProvider)
    assert hubtel_provider._secret == "HubtelWebhookSecret#2026"


def test_gra_sandbox_or_production_requires_https_and_api_key() -> None:
    base = _valid_staging_kwargs()
    no_https = {**base, "gra_evat_mode": "sandbox", "gra_evat_base_url": "http://gra.test"}
    with pytest.raises(ValidationError):
        Settings(**no_https)  # type: ignore[arg-type]

    no_key = {**base, "gra_evat_mode": "sandbox", "gra_evat_base_url": "https://gra.test"}
    with pytest.raises(ValidationError):
        Settings(**no_key)  # type: ignore[arg-type]

    valid_sandbox = {
        **base,
        "gra_evat_mode": "sandbox",
        "gra_evat_base_url": "https://gra.test",
        "gra_evat_api_key": "sandbox-api-key-value",
    }
    cfg = Settings(**valid_sandbox)  # type: ignore[arg-type]
    assert cfg.gra_evat_mode == "sandbox"


@pytest.mark.asyncio
async def test_rate_limiter_enforces_limit_and_bounds_distinct_keys() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=3)
    await limiter.check("k1", max_requests=2, window_seconds=60)
    await limiter.check("k1", max_requests=2, window_seconds=60)
    with pytest.raises(RateLimitError):
        await limiter.check("k1", max_requests=2, window_seconds=60)

    await limiter.check("k2", max_requests=2, window_seconds=60)
    await limiter.check("k3", max_requests=2, window_seconds=60)
    assert len(limiter._buckets) == 3

    # Adding a 4th key evicts the oldest key to stay bounded at max_keys=3
    await limiter.check("k4", max_requests=2, window_seconds=60)
    assert len(limiter._buckets) == 3
    assert "k4" in limiter._buckets
