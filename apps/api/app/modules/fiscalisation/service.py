import uuid
from typing import Any

from app.core.errors import NotFoundError
from app.core.time import utc_now
from app.modules.fiscalisation.adapter import (
    BaseGraEvatAdapter,
    GraAdapterError,
    build_gra_adapter,
)
from app.modules.fiscalisation.models import FiscalSubmission, FiscalSubmissionAttempt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def submit_fiscal_document(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_type: str,
    submission_ref: str,
    payload: dict[str, Any],
    sale_id: uuid.UUID | None = None,
    return_id: uuid.UUID | None = None,
    adapter: BaseGraEvatAdapter | None = None,
) -> FiscalSubmission:
    """
    Idempotently submit an INVOICE or CREDIT_NOTE to the configured GRA E-VAT adapter
    (mock/sandbox/production) while preserving attempt history.
    """
    active_adapter = adapter or build_gra_adapter()
    sub = (
        await session.execute(
            select(FiscalSubmission)
            .where(
                FiscalSubmission.tenant_id == tenant_id,
                FiscalSubmission.submission_ref == submission_ref,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    if sub is None:
        sub = FiscalSubmission(
            tenant_id=tenant_id,
            sale_id=sale_id,
            return_id=return_id,
            document_type=document_type,
            submission_ref=submission_ref,
            mode=active_adapter.mode,
            status="PENDING",
            is_simulation=(active_adapter.mode != "production"),
        )
        session.add(sub)
        await session.flush()

    if sub.status == "SIGNED" and sub.sdc_id and sub.qr_payload:
        return sub

    next_attempt_no = (
        int(
            (
                await session.execute(
                    select(func.coalesce(func.max(FiscalSubmissionAttempt.attempt_no), 0)).where(
                        FiscalSubmissionAttempt.submission_id == sub.id
                    )
                )
            ).scalar_one()
        )
        + 1
    )

    if sub.status in ("SUBMITTING", "UNKNOWN", "REQUIRES_RECONCILIATION"):
        reconciled = await active_adapter.reconcile(
            submission_ref=submission_ref, document_type=document_type
        )
        if reconciled is not None:
            sub.status = "SIGNED"
            sub.sdc_id = reconciled.sdc_id
            sub.qr_payload = reconciled.qr_payload
            sub.is_simulation = reconciled.is_simulation
            sub.error_message = None
            session.add(
                FiscalSubmissionAttempt(
                    tenant_id=tenant_id,
                    submission_id=sub.id,
                    attempt_no=next_attempt_no,
                    http_status=reconciled.http_status,
                    response_json=reconciled.raw_response,
                    attempted_at=utc_now(),
                )
            )
            await session.flush()
            return sub

    sub.status = "SUBMITTING"
    await session.flush()

    try:
        if document_type == "INVOICE":
            res = await active_adapter.submit_invoice(
                submission_ref=submission_ref, payload=payload
            )
        else:
            res = await active_adapter.submit_credit_note(
                submission_ref=submission_ref, payload=payload
            )
        sub.status = "SIGNED"
        sub.sdc_id = res.sdc_id
        sub.qr_payload = res.qr_payload
        sub.is_simulation = res.is_simulation
        sub.error_message = None
        session.add(
            FiscalSubmissionAttempt(
                tenant_id=tenant_id,
                submission_id=sub.id,
                attempt_no=next_attempt_no,
                http_status=res.http_status,
                response_json=res.raw_response,
                attempted_at=utc_now(),
            )
        )
    except GraAdapterError as exc:
        sub.status = "FAILED" if exc.is_client_reject else "UNKNOWN"
        sub.error_message = str(exc)
        session.add(
            FiscalSubmissionAttempt(
                tenant_id=tenant_id,
                submission_id=sub.id,
                attempt_no=next_attempt_no,
                http_status=exc.http_status,
                error_message=str(exc),
                attempted_at=utc_now(),
            )
        )

    await session.flush()
    return sub


async def retry_fiscal_submission(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    submission_id: uuid.UUID,
    adapter: BaseGraEvatAdapter | None = None,
) -> FiscalSubmission:
    sub = (
        await session.execute(
            select(FiscalSubmission).where(
                FiscalSubmission.id == submission_id,
                FiscalSubmission.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not sub:
        raise NotFoundError("FISCAL_SUBMISSION_NOT_FOUND", "Fiscal submission not found.")

    return await submit_fiscal_document(
        session,
        tenant_id=tenant_id,
        document_type=sub.document_type,
        submission_ref=sub.submission_ref,
        payload={"submission_ref": sub.submission_ref},
        sale_id=sub.sale_id,
        return_id=sub.return_id,
        adapter=adapter,
    )
