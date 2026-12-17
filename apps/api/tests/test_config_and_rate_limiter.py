import smtplib
from email.message import Message
from typing import Any

import httpx
import pytest
from app.core.config import Settings
from app.core.email import PostmarkEmailSender, ResendEmailSender, SmtpEmailSender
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


def _valid_staging_kwargs() -> dict[str, Any]:
    return {
        "app_env": "staging",
        "database_url": (
            "postgresql+psycopg://esisama_app:StrongStagingDbPass#2026@postgres:5432/esisama_staging"
        ),
        "jwt_secret_key": "S" * 40,
        "entitlement_ed25519_private_key_pem": _sample_ed25519_private_pem(),
        "momo_provider": "simulator",
        "momo_webhook_secret": "StagingMoMoWebhook#2026",
        "gra_evat_mode": "mock",
        "app_web_base_url": "https://staging-admin.esisama.example.com",
        "email_provider": "smtp",
        "email_from_address": "no-reply@esisama.example.com",
        "smtp_host": "smtp.example.com",
        "smtp_username": "esisama-smtp",
        "smtp_password": "StrongSmtpPassword#2026",
    }


def test_staging_accepts_hardened_settings() -> None:
    cfg = Settings(**_valid_staging_kwargs())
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
        Settings(**bad_jwt)

    # Missing Ed25519 key rejected
    bad_key = {**base, "entitlement_ed25519_private_key_pem": "  "}
    with pytest.raises(ValidationError):
        Settings(**bad_key)

    # Dev DB password rejected
    bad_db = {
        **base,
        "database_url": "postgresql+psycopg://esisama_app:esisama_app_dev@postgres:5432/esisama",
    }
    with pytest.raises(ValidationError):
        Settings(**bad_db)

    # Short DB password rejected
    short_db = {
        **base,
        "database_url": "postgresql+psycopg://esisama_app:shortpass@postgres:5432/esisama",
    }
    with pytest.raises(ValidationError):
        Settings(**short_db)


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_staging_and_production_fail_closed_on_memory_email_and_local_urls(
    env_name: str,
) -> None:
    base = _valid_staging_kwargs()
    base["app_env"] = env_name
    if env_name == "production":
        base["momo_provider"] = "hubtel"
        base["hubtel_webhook_secret"] = "HubtelLiveSecret#2026"

    # email_provider=memory rejected
    with pytest.raises(ValidationError):
        Settings(**{**base, "email_provider": "memory"})

    # .local email_from_address rejected
    with pytest.raises(ValidationError):
        Settings(**{**base, "email_from_address": "no-reply@esisama.local"})

    # Non-HTTPS or .local/localhost/127.0.0.1 app_web_base_url rejected
    for bad_url in (
        "http://admin.esisama.example.com",
        "https://admin.esisama.local",
        "https://localhost:5173",
        "https://127.0.0.1:5173",
    ):
        with pytest.raises(ValidationError):
            Settings(**{**base, "app_web_base_url": bad_url})

    # Missing SMTP host rejected
    with pytest.raises(ValidationError):
        Settings(**{**base, "smtp_host": ""})

    # Resend/Postmark without API key or with .local API base URL rejected
    with pytest.raises(ValidationError):
        Settings(**{**base, "email_provider": "resend", "email_api_key": ""})
    with pytest.raises(ValidationError):
        Settings(
            **{
                **base,
                "email_provider": "postmark",
                "email_api_key": "pm-key-123",
                "email_api_base_url": "https://mail.esisama.local",
            }
        )

    # Short platform rotation keys rejected
    with pytest.raises(ValidationError):
        Settings(**{**base, "platform_admin_api_key_previous": "too-short"})


def test_production_rejects_simulator_and_requires_provider_webhook_secret() -> None:
    base = _valid_staging_kwargs()
    base["app_env"] = "production"
    with pytest.raises(ValidationError):
        Settings(**base)

    missing_hubtel = {**base, "momo_provider": "hubtel", "hubtel_webhook_secret": ""}
    with pytest.raises(ValidationError):
        Settings(**missing_hubtel)

    missing_paystack = {**base, "momo_provider": "paystack", "paystack_webhook_secret": "short"}
    with pytest.raises(ValidationError):
        Settings(**missing_paystack)

    valid_prod = {
        **base,
        "momo_provider": "paystack",
        "paystack_webhook_secret": "PaystackWebhookSecret#2026",
    }
    cfg = Settings(**valid_prod)
    provider = get_payment_provider("paystack", cfg)
    assert isinstance(provider, PaystackPaymentProvider)
    assert provider._secret == "PaystackWebhookSecret#2026"

    hubtel_cfg = Settings(
        **{
            **base,
            "momo_provider": "hubtel",
            "hubtel_webhook_secret": "HubtelWebhookSecret#2026",
        }
    )
    hubtel_provider = get_payment_provider("hubtel", hubtel_cfg)
    assert isinstance(hubtel_provider, HubtelPaymentProvider)
    assert hubtel_provider._secret == "HubtelWebhookSecret#2026"


def test_gra_sandbox_or_production_requires_https_and_api_key() -> None:
    base = _valid_staging_kwargs()
    no_https = {**base, "gra_evat_mode": "sandbox", "gra_evat_base_url": "http://gra.test"}
    with pytest.raises(ValidationError):
        Settings(**no_https)

    no_key = {**base, "gra_evat_mode": "sandbox", "gra_evat_base_url": "https://gra.test"}
    with pytest.raises(ValidationError):
        Settings(**no_key)

    valid_sandbox = {
        **base,
        "gra_evat_mode": "sandbox",
        "gra_evat_base_url": "https://gra.test",
        "gra_evat_api_key": "sandbox-api-key-value",
    }
    cfg = Settings(**valid_sandbox)
    assert cfg.gra_evat_mode == "sandbox"


@pytest.mark.asyncio
async def test_smtp_and_http_email_provider_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. SMTP adapter (TLS + auth + Message-ID return)
    smtp_calls: list[dict[str, Any]] = []

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: float = 15.0) -> None:
            smtp_calls.append({"init": (host, port, timeout)})

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self, context: object = None) -> None:
            smtp_calls.append({"starttls": context is not None})

        def login(self, user: str, password: str) -> None:
            smtp_calls.append({"login": (user, password)})

        def send_message(self, msg: Message) -> None:
            smtp_calls.append({"to": msg["To"], "subject": msg["Subject"], "body": str(msg)})

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    smtp_sender = SmtpEmailSender(
        host="smtp.example.com",
        port=587,
        from_address="no-reply@esisama.example.com",
        username="mailer",
        password="secret",
        use_tls=True,
    )
    msg_id = await smtp_sender.send_email(
        to_email="owner@shop.example.com",
        subject="Verify",
        text_body="Click link",
        action_url="https://app.esisama.example.com/verify?token=abc",
    )
    assert msg_id
    assert any(c.get("starttls") is True for c in smtp_calls)
    assert any(c.get("login") == ("mailer", "secret") for c in smtp_calls)

    # 2. Resend HTTP adapter
    def resend_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer resend-test-key"
        assert request.url.path == "/emails"
        return httpx.Response(200, json={"id": "re_msg_12345"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(resend_handler)) as hc:
        resend = ResendEmailSender(
            api_key="resend-test-key",
            from_address="no-reply@esisama.example.com",
            http_client=hc,
        )
        re_id = await resend.send_email(
            to_email="owner@shop.example.com",
            subject="Verify",
            text_body="Body",
            action_url="https://app.esisama.example.com/verify",
        )
        assert re_id == "re_msg_12345"

    # 3. Postmark HTTP adapter
    def postmark_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Postmark-Server-Token"] == "pm-test-key"
        assert request.url.path == "/email"
        return httpx.Response(200, json={"ErrorCode": 0, "MessageID": "pm-msg-67890"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(postmark_handler)) as hc:
        pm = PostmarkEmailSender(
            api_key="pm-test-key",
            from_address="no-reply@esisama.example.com",
            http_client=hc,
        )
        pm_id = await pm.send_email(
            to_email="owner@shop.example.com",
            subject="Activate",
            text_body="Body",
            action_url="https://app.esisama.example.com/activate",
        )
        assert pm_id == "pm-msg-67890"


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
