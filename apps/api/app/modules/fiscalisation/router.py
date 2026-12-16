import uuid

from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.time import to_utc_iso
from app.modules.access.dependencies import AuthPrincipal, require_permissions
from app.modules.fiscalisation.models import FiscalSubmission, FiscalSubmissionAttempt
from app.modules.fiscalisation.service import retry_fiscal_submission
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/fiscal", tags=["Fiscalisation"])


@router.get("/submissions", response_model=ApiSuccessEnvelope[list[dict[str, object]]])
async def list_fiscal_submissions(
    request: Request,
    principal: AuthPrincipal = Depends(require_permissions("sales:read")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[list[dict[str, object]]]:
    subs = (
        (
            await session.execute(
                select(FiscalSubmission)
                .where(FiscalSubmission.tenant_id == principal.tenant_id)
                .order_by(FiscalSubmission.updated_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    items: list[dict[str, object]] = []
    for s in subs:
        attempts = (
            (
                await session.execute(
                    select(FiscalSubmissionAttempt)
                    .where(
                        FiscalSubmissionAttempt.tenant_id == principal.tenant_id,
                        FiscalSubmissionAttempt.submission_id == s.id,
                    )
                    .order_by(FiscalSubmissionAttempt.attempt_no.asc())
                )
            )
            .scalars()
            .all()
        )
        items.append(
            {
                "id": str(s.id),
                "sale_id": str(s.sale_id) if s.sale_id else None,
                "return_id": str(s.return_id) if s.return_id else None,
                "document_type": s.document_type,
                "submission_ref": s.submission_ref,
                "mode": s.mode,
                "status": s.status,
                "sdc_id": s.sdc_id,
                "qr_payload": s.qr_payload,
                "is_simulation": s.is_simulation,
                "error_message": s.error_message,
                "updated_at_utc": to_utc_iso(s.updated_at),
                "attempts": [
                    {
                        "attempt_no": a.attempt_no,
                        "http_status": a.http_status,
                        "error_message": a.error_message,
                        "attempted_at_utc": to_utc_iso(a.attempted_at),
                    }
                    for a in attempts
                ],
            }
        )
    return success_response(items, request)


@router.post(
    "/submissions/{submission_id}/retry",
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def post_retry_fiscal_submission(
    request: Request,
    submission_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require_permissions("sales:create")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    sub = await retry_fiscal_submission(
        session, tenant_id=principal.tenant_id, submission_id=submission_id
    )
    return success_response(
        {
            "id": str(sub.id),
            "status": sub.status,
            "sdc_id": sub.sdc_id,
            "qr_payload": sub.qr_payload,
            "is_simulation": sub.is_simulation,
        },
        request,
    )
