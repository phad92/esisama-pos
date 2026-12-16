from dataclasses import dataclass
from typing import Protocol

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger("esisama.email")


@dataclass(frozen=True, slots=True)
class SentEmailMessage:
    to_email: str
    subject: str
    text_body: str
    action_url: str


class EmailSender(Protocol):
    """Pluggable outbound transactional email interface."""

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        action_url: str,
    ) -> None: ...


class InMemoryLoggingEmailSender:
    """
    Development/staging transactional email sender that records messages in memory for tests
    and logs non-sensitive delivery metadata without exposing raw tokens in staging/production.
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
    ) -> None:
        cfg = get_settings()
        self.outbox.append(
            SentEmailMessage(
                to_email=to_email,
                subject=subject,
                text_body=text_body,
                action_url=action_url,
            )
        )
        local, _, domain = to_email.partition("@")
        masked = f"{local[:2]}***@{domain}" if domain else "***"
        logger.info(
            "transactional_email_dispatched",
            extra={
                "extra_data": {
                    "recipient_masked": masked,
                    "subject": subject,
                    "env": cfg.app_env,
                }
            },
        )

    def clear(self) -> None:
        self.outbox.clear()


_default_sender = InMemoryLoggingEmailSender()


def get_email_sender() -> InMemoryLoggingEmailSender:
    return _default_sender


def reset_email_outbox() -> None:
    _default_sender.clear()
