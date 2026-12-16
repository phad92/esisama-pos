import hashlib
import hmac
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings, get_settings
from app.core.uuidv7 import uuid7


@dataclass(frozen=True, slots=True)
class ProviderCollectResult:
    provider_ref: str
    status: str  # pending | confirmed | failed | timed_out
    raw_response: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProviderStatusResult:
    provider_ref: str
    status: str  # pending | confirmed | failed | timed_out | reversed
    raw_response: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ParsedWebhookEvent:
    external_event_id: str
    provider_ref: str
    status: str  # pending | confirmed | failed | timed_out | reversed
    raw_payload: dict[str, Any]


class PaymentProvider(ABC):
    """Pluggable Mobile Money payment provider interface (ADR-006)."""

    provider_id: str

    @abstractmethod
    async def initiate_collect(
        self,
        *,
        payment_id: str,
        amount_minor: int,
        currency: str,
        customer_phone: str,
        idempotency_key: str,
    ) -> ProviderCollectResult:
        """Initiate an async MoMo collect request."""

    @abstractmethod
    async def verify_status(self, *, provider_ref: str) -> ProviderStatusResult:
        """Poll provider transaction status."""

    @abstractmethod
    def verify_webhook_signature(self, *, raw_body: bytes, headers: dict[str, str]) -> bool:
        """Verify cryptographic webhook signature before processing payload."""

    @abstractmethod
    def parse_webhook_event(self, *, raw_body: bytes) -> ParsedWebhookEvent:
        """Parse verified webhook JSON payload into canonical event."""

    @abstractmethod
    async def initiate_refund(
        self, *, provider_ref: str, amount_minor: int, reason: str
    ) -> dict[str, Any]:
        """Initiate refund/reversal on provider."""


class SimulatorPaymentProvider(PaymentProvider):
    """Local signed-webhook MoMo simulator using HMAC-SHA256 (`X-Esisama-Signature`)."""

    provider_id = "simulator"

    def __init__(self, webhook_secret: str) -> None:
        self._secret = webhook_secret

    @staticmethod
    def sign_payload(raw_body: bytes, secret: str) -> str:
        return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    async def initiate_collect(
        self,
        *,
        payment_id: str,
        amount_minor: int,
        currency: str,
        customer_phone: str,
        idempotency_key: str,
    ) -> ProviderCollectResult:
        ref = f"SIM-{str(uuid7())[:18].upper()}"
        return ProviderCollectResult(
            provider_ref=ref,
            status="pending",
            raw_response={
                "provider": "simulator",
                "provider_ref": ref,
                "status": "pending",
                "amount_minor": amount_minor,
                "currency": currency,
            },
        )

    async def verify_status(self, *, provider_ref: str) -> ProviderStatusResult:
        return ProviderStatusResult(
            provider_ref=provider_ref,
            status="pending",
            raw_response={
                "provider": "simulator",
                "provider_ref": provider_ref,
                "status": "pending",
            },
        )

    def verify_webhook_signature(self, *, raw_body: bytes, headers: dict[str, str]) -> bool:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        sig = lower_headers.get("x-esisama-signature", "").strip()
        if not sig:
            return False
        expected = self.sign_payload(raw_body, self._secret)
        return hmac.compare_digest(sig, expected)

    def parse_webhook_event(self, *, raw_body: bytes) -> ParsedWebhookEvent:
        data = json.loads(raw_body.decode("utf-8"))
        return ParsedWebhookEvent(
            external_event_id=str(data["event_id"]),
            provider_ref=str(data["provider_ref"]),
            status=str(data["status"]).lower(),
            raw_payload=dict(data),
        )

    async def initiate_refund(
        self, *, provider_ref: str, amount_minor: int, reason: str
    ) -> dict[str, Any]:
        return {
            "provider": "simulator",
            "provider_ref": provider_ref,
            "refund_ref": f"SIM-RF-{str(uuid7())[:12].upper()}",
            "amount_minor": amount_minor,
            "reason": reason,
            "status": "reversed",
        }


class HubtelPaymentProvider(PaymentProvider):
    """Hubtel Mobile Money adapter skeleton (ADR-006)."""

    provider_id = "hubtel"

    def __init__(self, webhook_secret: str) -> None:
        self._secret = webhook_secret

    async def initiate_collect(
        self,
        *,
        payment_id: str,
        amount_minor: int,
        currency: str,
        customer_phone: str,
        idempotency_key: str,
    ) -> ProviderCollectResult:
        ref = f"HUB-{idempotency_key[:16]}"
        return ProviderCollectResult(
            provider_ref=ref,
            status="pending",
            raw_response={"provider": "hubtel", "client_reference": ref, "status": "pending"},
        )

    async def verify_status(self, *, provider_ref: str) -> ProviderStatusResult:
        return ProviderStatusResult(
            provider_ref=provider_ref,
            status="pending",
            raw_response={"provider": "hubtel", "provider_ref": provider_ref, "status": "pending"},
        )

    def verify_webhook_signature(self, *, raw_body: bytes, headers: dict[str, str]) -> bool:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        sig = lower_headers.get("x-hubtel-signature", "").strip()
        if not sig or not self._secret:
            return False
        expected = hmac.new(self._secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def parse_webhook_event(self, *, raw_body: bytes) -> ParsedWebhookEvent:
        data = json.loads(raw_body.decode("utf-8"))
        payload = data.get("Data", data)
        raw_status = str(payload.get("Status", data.get("status", "pending"))).lower()
        status_map = {
            "success": "confirmed",
            "paid": "confirmed",
            "confirmed": "confirmed",
            "failed": "failed",
            "timeout": "timed_out",
            "timed_out": "timed_out",
            "reversed": "reversed",
        }
        return ParsedWebhookEvent(
            external_event_id=str(
                data.get("ResponseCode", "")
                + ":"
                + str(payload.get("TransactionId", payload.get("event_id", "")))
            ),
            provider_ref=str(payload.get("ClientReference", payload.get("provider_ref", ""))),
            status=status_map.get(raw_status, "pending"),
            raw_payload=dict(data),
        )

    async def initiate_refund(
        self, *, provider_ref: str, amount_minor: int, reason: str
    ) -> dict[str, Any]:
        return {"provider": "hubtel", "provider_ref": provider_ref, "status": "pending_refund"}


class PaystackPaymentProvider(PaymentProvider):
    """Paystack Mobile Money adapter skeleton (`x-paystack-signature` HMAC-SHA512)."""

    provider_id = "paystack"

    def __init__(self, webhook_secret: str) -> None:
        self._secret = webhook_secret

    async def initiate_collect(
        self,
        *,
        payment_id: str,
        amount_minor: int,
        currency: str,
        customer_phone: str,
        idempotency_key: str,
    ) -> ProviderCollectResult:
        ref = f"PSK-{idempotency_key[:16]}"
        return ProviderCollectResult(
            provider_ref=ref,
            status="pending",
            raw_response={"provider": "paystack", "reference": ref, "status": "pending"},
        )

    async def verify_status(self, *, provider_ref: str) -> ProviderStatusResult:
        return ProviderStatusResult(
            provider_ref=provider_ref,
            status="pending",
            raw_response={"provider": "paystack", "reference": provider_ref, "status": "pending"},
        )

    def verify_webhook_signature(self, *, raw_body: bytes, headers: dict[str, str]) -> bool:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        sig = lower_headers.get("x-paystack-signature", "").strip()
        if not sig or not self._secret:
            return False
        expected = hmac.new(self._secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(sig, expected)

    def parse_webhook_event(self, *, raw_body: bytes) -> ParsedWebhookEvent:
        body = json.loads(raw_body.decode("utf-8"))
        event_name = str(body.get("event", ""))
        data = body.get("data", {})
        status = "pending"
        if event_name == "charge.success":
            status = "confirmed"
        elif event_name in ("charge.failed", "charge.abandoned"):
            status = "failed"
        elif event_name in ("refund.processed", "charge.dispute.create"):
            status = "reversed"
        return ParsedWebhookEvent(
            external_event_id=str(data.get("id", body.get("event_id", ""))),
            provider_ref=str(data.get("reference", "")),
            status=status,
            raw_payload=dict(body),
        )

    async def initiate_refund(
        self, *, provider_ref: str, amount_minor: int, reason: str
    ) -> dict[str, Any]:
        return {"provider": "paystack", "provider_ref": provider_ref, "status": "pending_refund"}


def get_payment_provider(provider_id: str, settings: Settings | None = None) -> PaymentProvider:
    cfg = settings or get_settings()
    if provider_id == "simulator":
        return SimulatorPaymentProvider(cfg.momo_webhook_secret)
    if provider_id == "hubtel":
        secret = (
            cfg.hubtel_webhook_secret
            if cfg.app_env in ("staging", "production")
            else (cfg.hubtel_webhook_secret or cfg.momo_webhook_secret)
        )
        return HubtelPaymentProvider(secret)
    if provider_id == "paystack":
        secret = (
            cfg.paystack_webhook_secret
            if cfg.app_env in ("staging", "production")
            else (cfg.paystack_webhook_secret or cfg.momo_webhook_secret)
        )
        return PaystackPaymentProvider(secret)
    raise ValueError(f"Unsupported payment provider: {provider_id}")
