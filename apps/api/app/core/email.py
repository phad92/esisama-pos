import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any, Protocol

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.uuidv7 import uuid7

logger = get_logger("esisama.email")

DEFAULT_RESEND_BASE_URL = "https://api.resend.com"
DEFAULT_POSTMARK_BASE_URL = "https://api.postmarkapp.com"


@dataclass(frozen=True, slots=True)
class SentEmailMessage:
    to_email: str
    subject: str
    text_body: str
    action_url: str


class EmailProvider(Protocol):
    """Pluggable outbound transactional email interface."""

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> str: ...


EmailSender = EmailProvider


def _mask_email(to_email: str) -> str:
    local, _, domain = to_email.partition("@")
    return f"{local[:2]}***@{domain}" if domain else "***"


def _format_from_header(from_address: str, from_name: str) -> str:
    clean_addr = from_address.strip()
    clean_name = from_name.strip()
    return formataddr((clean_name, clean_addr)) if clean_name else clean_addr


class InMemoryEmailSender:
    """
    Development/test transactional email sender that records messages in memory
    and logs non-sensitive delivery metadata without exposing raw tokens.
    """

    def __init__(self) -> None:
        self.outbox: list[SentEmailMessage] = []

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> str:
        cfg = get_settings()
        msg_id = f"mem-{uuid7()}"
        self.outbox.append(
            SentEmailMessage(
                to_email=to_email,
                subject=subject,
                text_body=text_body,
                action_url=action_url,
            )
        )
        logger.info(
            "transactional_email_dispatched",
            extra={
                "extra_data": {
                    "provider": "memory",
                    "recipient_masked": _mask_email(to_email),
                    "subject": subject,
                    "message_id": msg_id,
                    "env": cfg.app_env,
                }
            },
        )
        return msg_id

    def clear(self) -> None:
        self.outbox.clear()


InMemoryLoggingEmailSender = InMemoryEmailSender


class SmtpEmailSender:
    """Transactional email sender backed by standard-library smtplib in a worker thread."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        from_address: str,
        from_name: str = "Esisama POS",
        username: str = "",
        password: str = "",
        use_tls: bool = True,
        use_ssl: bool = False,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._host = host
        self._port = port
        self._from_address = from_address
        self._from_name = from_name
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._use_ssl = use_ssl
        self._timeout_seconds = timeout_seconds

    def _send_sync(self, msg: EmailMessage) -> str:
        if self._use_ssl:
            with smtplib.SMTP_SSL(
                self._host,
                self._port,
                timeout=self._timeout_seconds,
                context=ssl.create_default_context(),
            ) as client:
                if self._username and self._password:
                    client.login(self._username, self._password)
                client.send_message(msg)
        else:
            with smtplib.SMTP(
                self._host,
                self._port,
                timeout=self._timeout_seconds,
            ) as client:
                if self._use_tls:
                    client.starttls(context=ssl.create_default_context())
                if self._username and self._password:
                    client.login(self._username, self._password)
                client.send_message(msg)
        return str(msg["Message-ID"]).strip("<>")

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> str:
        if not self._host.strip():
            raise RuntimeError("SMTP_HOST is not configured")

        _, _, from_domain = self._from_address.partition("@")
        msg = EmailMessage()
        msg["From"] = _format_from_header(self._from_address, self._from_name)
        msg["To"] = to_email
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=from_domain or None)
        body = text_body if action_url in text_body else f"{text_body}\n\n{action_url}"
        msg.set_content(body)

        msg_id = await asyncio.to_thread(self._send_sync, msg)
        logger.info(
            "transactional_email_dispatched",
            extra={
                "extra_data": {
                    "provider": "smtp",
                    "recipient_masked": _mask_email(to_email),
                    "subject": subject,
                    "message_id": msg_id,
                }
            },
        )
        return msg_id


class ResendEmailSender:
    """Transactional email sender using the Resend HTTPS API."""

    def __init__(
        self,
        *,
        api_key: str,
        from_address: str,
        from_name: str = "Esisama POS",
        base_url: str = DEFAULT_RESEND_BASE_URL,
        timeout_seconds: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._from_address = from_address
        self._from_name = from_name
        self._base_url = (base_url.strip() or DEFAULT_RESEND_BASE_URL).rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> str:
        if not self._api_key.strip():
            raise RuntimeError("EMAIL_API_KEY is not configured for Resend")

        body = text_body if action_url in text_body else f"{text_body}\n\n{action_url}"
        payload: dict[str, Any] = {
            "from": _format_from_header(self._from_address, self._from_name),
            "to": [to_email],
            "subject": subject,
            "text": body,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        if self._http_client is not None:
            resp = await self._http_client.post(
                f"{self._base_url}/emails", json=payload, headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                resp = await client.post(f"{self._base_url}/emails", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        msg_id = str(data.get("id") or "").strip()
        if not msg_id:
            raise RuntimeError("Resend API response missing message id")
        logger.info(
            "transactional_email_dispatched",
            extra={
                "extra_data": {
                    "provider": "resend",
                    "recipient_masked": _mask_email(to_email),
                    "subject": subject,
                    "message_id": msg_id,
                }
            },
        )
        return msg_id


class PostmarkEmailSender:
    """Transactional email sender using the Postmark HTTPS API."""

    def __init__(
        self,
        *,
        api_key: str,
        from_address: str,
        from_name: str = "Esisama POS",
        base_url: str = DEFAULT_POSTMARK_BASE_URL,
        timeout_seconds: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._from_address = from_address
        self._from_name = from_name
        self._base_url = (base_url.strip() or DEFAULT_POSTMARK_BASE_URL).rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> str:
        if not self._api_key.strip():
            raise RuntimeError("EMAIL_API_KEY is not configured for Postmark")

        body = text_body if action_url in text_body else f"{text_body}\n\n{action_url}"
        payload: dict[str, Any] = {
            "From": _format_from_header(self._from_address, self._from_name),
            "To": to_email,
            "Subject": subject,
            "TextBody": body,
            "MessageStream": "outbound",
        }
        headers = {
            "X-Postmark-Server-Token": self._api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self._http_client is not None:
            resp = await self._http_client.post(
                f"{self._base_url}/email", json=payload, headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                resp = await client.post(f"{self._base_url}/email", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        error_code = int(data.get("ErrorCode", 0))
        if error_code != 0:
            raise RuntimeError(
                f"Postmark API rejected message (ErrorCode={error_code}): {data.get('Message')}"
            )
        msg_id = str(data.get("MessageID") or "").strip()
        if not msg_id:
            raise RuntimeError("Postmark API response missing MessageID")
        logger.info(
            "transactional_email_dispatched",
            extra={
                "extra_data": {
                    "provider": "postmark",
                    "recipient_masked": _mask_email(to_email),
                    "subject": subject,
                    "message_id": msg_id,
                }
            },
        )
        return msg_id


_default_sender = InMemoryEmailSender()


def get_email_sender(settings: Settings | None = None) -> EmailProvider:
    """Return the configured EmailProvider implementation."""
    cfg = settings or get_settings()
    if cfg.email_provider == "memory":
        return _default_sender
    if cfg.email_provider == "smtp":
        return SmtpEmailSender(
            host=cfg.smtp_host,
            port=cfg.smtp_port,
            from_address=cfg.email_from_address,
            from_name=cfg.email_from_name,
            username=cfg.smtp_username,
            password=cfg.smtp_password,
            use_tls=cfg.smtp_use_tls,
            use_ssl=cfg.smtp_use_ssl,
        )
    if cfg.email_provider == "resend":
        return ResendEmailSender(
            api_key=cfg.email_api_key,
            from_address=cfg.email_from_address,
            from_name=cfg.email_from_name,
            base_url=cfg.email_api_base_url or DEFAULT_RESEND_BASE_URL,
        )
    if cfg.email_provider == "postmark":
        return PostmarkEmailSender(
            api_key=cfg.email_api_key,
            from_address=cfg.email_from_address,
            from_name=cfg.email_from_name,
            base_url=cfg.email_api_base_url or DEFAULT_POSTMARK_BASE_URL,
        )
    raise ValueError(f"Unsupported email provider: {cfg.email_provider}")


def reset_email_outbox() -> None:
    _default_sender.clear()
