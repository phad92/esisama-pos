import base64
import json
from typing import Any

from fastapi import Request
from pydantic import BaseModel

from app.core.errors import AppError, get_request_id
from app.core.time import to_utc_iso, utc_now


class ApiMeta(BaseModel):
    request_id: str
    server_time_utc: str


class ApiSuccessEnvelope[T](BaseModel):
    ok: bool = True
    data: T
    meta: ApiMeta


class CursorPaginationMeta(BaseModel):
    cursor: str | None = None
    next_cursor: str | None = None
    has_more: bool = False
    limit: int


class PaginatedData[T](BaseModel):
    items: list[T]
    pagination: CursorPaginationMeta


def success_response[T](data: T, request: Request) -> ApiSuccessEnvelope[T]:
    """Wrap response data in the canonical /api/v1 success envelope."""
    return ApiSuccessEnvelope(
        ok=True,
        data=data,
        meta=ApiMeta(
            request_id=get_request_id(request),
            server_time_utc=to_utc_iso(utc_now()),
        ),
    )


def encode_cursor(payload: dict[str, Any]) -> str:
    """Encode an opaque keyset pagination cursor."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    """Decode and validate an opaque keyset pagination cursor."""
    try:
        padded = cursor + "=" * ((4 - len(cursor) % 4) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Cursor must decode to a JSON object")
        return parsed
    except Exception as exc:
        raise AppError(
            code="INVALID_CURSOR",
            message="Invalid pagination cursor.",
            status_code=400,
        ) from exc
