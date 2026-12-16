from typing import Annotated

from app.core.config import get_settings
from app.core.db import get_db_session
from app.core.envelope import ApiSuccessEnvelope, success_response
from app.core.middleware import rate_limiter
from app.modules.access.dependencies import (
    AuthPrincipal,
    get_current_principal,
    require_permissions,
)
from app.modules.onboarding.service import (
    activate_assisted_owner,
    compute_onboarding_state,
    provision_tenant_transactional,
    resend_verification_email,
    update_onboarding_state,
    verify_email_token_and_login,
)
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

EmailAddress = Annotated[
    str,
    Field(min_length=5, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])


class RegisterBusinessRequest(BaseModel):
    business_name: str = Field(min_length=2, max_length=128)
    owner_full_name: str = Field(min_length=2, max_length=128)
    owner_email: EmailAddress
    password: str = Field(min_length=8, max_length=128)
    owner_phone: str | None = Field(default=None, max_length=32)
    business_type: str | None = Field(default="general_retail", max_length=64)
    tin: str | None = Field(default=None, max_length=64)
    slug: str | None = Field(default=None, min_length=2, max_length=72)
    country_code: str = Field(default="GH", min_length=2, max_length=2)
    currency_code: str = Field(default="GHS", min_length=3, max_length=3)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=12, max_length=256)


class ResendVerificationRequest(BaseModel):
    email: EmailAddress


class ActivateOwnerRequest(BaseModel):
    token: str = Field(min_length=12, max_length=256)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, min_length=2, max_length=128)


class UpdateOnboardingStateRequest(BaseModel):
    current_step: str | None = Field(default=None, max_length=48)
    completed_steps: list[str] | None = None
    inventory_tracking_enabled: bool | None = None
    mark_complete: bool | None = None


@router.post(
    "/register",
    status_code=201,
    response_model=ApiSuccessEnvelope[dict[str, object]],
)
async def register_business(
    request: Request,
    body: RegisterBusinessRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"onb_register:{client_ip}",
        settings.rate_limit_onboarding_requests,
        settings.rate_limit_onboarding_window_seconds,
    )
    res = await provision_tenant_transactional(
        session,
        business_name=body.business_name,
        owner_email=str(body.owner_email),
        owner_full_name=body.owner_full_name,
        owner_password=body.password,
        owner_phone=body.owner_phone,
        business_type=body.business_type,
        tin=body.tin,
        requested_slug=body.slug,
        country_code=body.country_code,
        currency_code=body.currency_code,
        acquisition_mode="self_service",
    )
    payload: dict[str, object] = {
        "tenant_id": res["tenant_id"],
        "slug": res["slug"],
        "name": res["name"],
        "owner_email": res["owner_email"],
        "subscription_status": res["subscription_status"],
        "trial_ends_at_utc": res["trial_ends_at_utc"],
        "verification_required": True,
    }
    if settings.app_env in ("development", "test"):
        payload["dev_verification_token"] = res["raw_token"]
    return success_response(payload, request)


@router.post("/verify-email", response_model=ApiSuccessEnvelope[dict[str, object]])
async def verify_email(
    request: Request,
    body: VerifyEmailRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"onb_verify:{client_ip}",
        settings.rate_limit_onboarding_requests,
        settings.rate_limit_onboarding_window_seconds,
    )
    result = await verify_email_token_and_login(session, raw_token=body.token)
    return success_response(result, request)


@router.post("/resend-verification", response_model=ApiSuccessEnvelope[dict[str, object]])
async def resend_verification(
    request: Request,
    body: ResendVerificationRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"onb_resend:{client_ip}:{str(body.email).lower()}",
        3,
        settings.rate_limit_onboarding_window_seconds,
    )
    res = await resend_verification_email(session, email=str(body.email))
    payload: dict[str, object] = {"sent": True}
    if res["dev_verification_token"] is not None:
        payload["dev_verification_token"] = res["dev_verification_token"]
    return success_response(payload, request)


@router.post("/activate-owner", response_model=ApiSuccessEnvelope[dict[str, object]])
async def activate_owner(
    request: Request,
    body: ActivateOwnerRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    await rate_limiter.check(
        f"onb_activate:{client_ip}",
        settings.rate_limit_onboarding_requests,
        settings.rate_limit_onboarding_window_seconds,
    )
    result = await activate_assisted_owner(
        session,
        raw_token=body.token,
        password=body.password,
        full_name=body.full_name,
    )
    return success_response(result, request)


@router.get("/state", response_model=ApiSuccessEnvelope[dict[str, object]])
async def get_onboarding_state(
    request: Request,
    principal: AuthPrincipal = Depends(get_current_principal),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    state = await compute_onboarding_state(session, tenant_id=principal.tenant_id)
    return success_response(state, request)


@router.patch("/state", response_model=ApiSuccessEnvelope[dict[str, object]])
async def patch_onboarding_state(
    request: Request,
    body: UpdateOnboardingStateRequest,
    principal: AuthPrincipal = Depends(require_permissions("settings:manage")),
    session: AsyncSession = Depends(get_db_session),
) -> ApiSuccessEnvelope[dict[str, object]]:
    state = await update_onboarding_state(
        session,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        current_step=body.current_step,
        completed_steps=body.completed_steps,
        inventory_tracking_enabled=body.inventory_tracking_enabled,
        mark_complete=body.mark_complete,
    )
    return success_response(state, request)
