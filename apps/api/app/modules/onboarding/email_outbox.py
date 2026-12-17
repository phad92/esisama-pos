import asyncio
import uuid
from datetime import timedelta

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.email import EmailProvider, _mask_email, get_email_sender
from app.core.logging import get_logger
from app.core.time import utc_now
from app.modules.onboarding.models import EmailOutbox
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger("esisama.email_outbox")


def compute_backoff_seconds(attempt_no: int) -> int:
    """Compute exponential retry backoff in seconds, capped at 1 hour."""
    exponent = max(attempt_no - 1, 0)
    return int(min(30 * (2**exponent), 3600))


async def enqueue_email(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    recipient_email: str,
    template_type: str,
    subject: str,
    text_body: str,
    action_url: str,
    max_attempts: int = 5,
) -> EmailOutbox:
    """
    Persist an EmailOutbox record inside the caller's active database transaction.
    Rolled-back transactions will never emit outbound email.
    """
    now = utc_now()
    row = EmailOutbox(
        tenant_id=tenant_id,
        recipient_email=recipient_email.strip().lower(),
        template_type=template_type.strip(),
        subject=subject.strip(),
        text_body=text_body,
        action_url=action_url,
        status="pending",
        attempt_count=0,
        max_attempts=max_attempts,
        next_attempt_at_utc=now,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def process_email_outbox_once(
    session: AsyncSession,
    *,
    limit: int = 20,
    sender: EmailProvider | None = None,
) -> dict[str, int]:
    """
    Claim a batch of due email_outbox rows via SECURITY DEFINER helpers and attempt
    delivery through the configured EmailProvider, recording each attempt and updating
    status with exponential backoff or dead_letter after max_attempts.
    """
    settings = get_settings()
    active_sender = sender or get_email_sender(settings)
    provider_name = settings.email_provider

    claimed_rows = (
        (
            await session.execute(
                text(
                    "SELECT id, tenant_id, recipient_email, template_type, subject, "
                    "text_body, action_url, attempt_count, max_attempts "
                    "FROM claim_pending_email_outbox_batch(:limit)"
                ),
                {"limit": limit},
            )
        )
        .mappings()
        .all()
    )

    sent_count = 0
    failed_count = 0
    dead_letter_count = 0

    for row in claimed_rows:
        outbox_id = uuid.UUID(str(row["id"]))
        tenant_id = uuid.UUID(str(row["tenant_id"]))
        recipient_email = str(row["recipient_email"])
        template_type = str(row["template_type"])
        subject = str(row["subject"])
        text_body = str(row["text_body"])
        action_url = str(row["action_url"])
        next_attempt_no = int(row["attempt_count"]) + 1
        max_attempts = int(row["max_attempts"])

        try:
            message_id = await active_sender.send_email(
                to_email=recipient_email,
                subject=subject,
                text_body=text_body,
                action_url=action_url,
            )
            await session.execute(
                text(
                    "SELECT finalize_email_outbox_attempt("
                    ":outbox_id, :tenant_id, :provider, true, :message_id, NULL, NULL, 'sent'"
                    ")"
                ),
                {
                    "outbox_id": outbox_id,
                    "tenant_id": tenant_id,
                    "provider": provider_name,
                    "message_id": message_id,
                },
            )
            sent_count += 1
        except Exception as exc:
            is_dead_letter = next_attempt_no >= max_attempts
            terminal_status = "dead_letter" if is_dead_letter else "failed"
            next_attempt_at = (
                None
                if is_dead_letter
                else utc_now() + timedelta(seconds=compute_backoff_seconds(next_attempt_no))
            )
            err_msg = f"{type(exc).__name__}: {exc}"[:1000]
            await session.execute(
                text(
                    "SELECT finalize_email_outbox_attempt("
                    ":outbox_id, :tenant_id, :provider, false, NULL, :error, "
                    ":next_attempt_at, :terminal_status"
                    ")"
                ),
                {
                    "outbox_id": outbox_id,
                    "tenant_id": tenant_id,
                    "provider": provider_name,
                    "error": err_msg,
                    "next_attempt_at": next_attempt_at,
                    "terminal_status": terminal_status,
                },
            )
            logger.warning(
                "email_outbox_delivery_failed",
                extra={
                    "extra_data": {
                        "outbox_id": str(outbox_id),
                        "template_type": template_type,
                        "recipient_masked": _mask_email(recipient_email),
                        "attempt_no": next_attempt_no,
                        "status": terminal_status,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            if is_dead_letter:
                dead_letter_count += 1
            else:
                failed_count += 1

    return {
        "claimed": len(claimed_rows),
        "sent": sent_count,
        "failed": failed_count,
        "dead_lettered": dead_letter_count,
    }


async def run_email_outbox_worker(stop_event: asyncio.Event) -> None:
    """Background loop draining pending email_outbox batches until stop_event is set."""
    factory = get_session_factory()
    while not stop_event.is_set():
        settings = get_settings()
        try:
            async with factory() as session:
                await process_email_outbox_once(session)
                if session.in_transaction():
                    await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "email_outbox_worker_iteration_failed",
                extra={"extra_data": {"error_type": type(exc).__name__}},
            )
        try:
            await asyncio.wait_for(
                stop_event.wait(),
                timeout=settings.email_outbox_poll_interval_seconds,
            )
        except TimeoutError:
            continue
