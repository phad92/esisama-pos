import logging

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.errors import error_envelope, get_request_id
from app.modules.synchronisation.service import evaluate_client_compatibility
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/health", tags=["Health & Compatibility"])
logger = logging.getLogger(__name__)


@router.get("/live", response_model=ApiSuccessEnvelope[dict[str, str]])
async def health_live(request: Request) -> ApiSuccessEnvelope[dict[str, str]]:
    return success_response({"status": "alive"}, request)


@router.get("/ready", response_model=None)
async def health_ready(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, str]] | JSONResponse:
    try:
        await session.execute(text("SELECT 1"))
        return success_response({"status": "ready", "database": "connected"}, request)
    except Exception as exc:
        logger.exception("Database readiness check failed: %s", exc)
        return JSONResponse(
            status_code=503,
            content=error_envelope(
                code="DATABASE_UNAVAILABLE",
                message="Database readiness check failed.",
                request_id=get_request_id(request),
            ),
        )


@router.get("/compatibility", response_model=ApiSuccessEnvelope[dict[str, str]])
async def health_compatibility(
    request: Request,
    x_esisama_client_version: str = Header(default="1.0.0"),
) -> ApiSuccessEnvelope[dict[str, str]]:
    settings = get_settings()
    compat_status = evaluate_client_compatibility(
        x_esisama_client_version,
        settings.min_supported_client_version,
        settings.latest_client_version,
    )
    return success_response(
        {
            "status": compat_status,
            "client_version": x_esisama_client_version,
            "min_supported_version": settings.min_supported_client_version,
            "latest_version": settings.latest_client_version,
            "channel": settings.client_release_channel,
        },
        request,
    )
