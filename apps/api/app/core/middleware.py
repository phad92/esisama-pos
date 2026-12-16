import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.core.errors import RateLimitError
from app.core.logging import (
    branch_id_ctx,
    get_logger,
    request_id_ctx,
    tenant_id_ctx,
    terminal_id_ctx,
)
from app.core.uuidv7 import uuid7

logger = get_logger("esisama.http")


class SlidingWindowRateLimiter:
    """Async-safe sliding window rate limiter for auth and sensitive endpoints."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, key: str, max_requests: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - float(window_seconds)
        async with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                raise RateLimitError(retry_after_seconds=retry_after)
            bucket.append(now)

    async def reset(self) -> None:
        async with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


async def request_context_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """
    Bind request_id, clear tenant/branch/terminal context, and emit safe structured access logs.
    """
    incoming_rid = request.headers.get("X-Request-ID")
    req_id = incoming_rid.strip() if incoming_rid and incoming_rid.strip() else str(uuid7())
    request.state.request_id = req_id

    tok_rid = request_id_ctx.set(req_id)
    tok_tid = tenant_id_ctx.set("-")
    tok_bid = branch_id_ctx.set("-")
    tok_term = terminal_id_ctx.set("-")

    started = time.perf_counter()
    try:
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        response.headers["X-Request-ID"] = req_id
        logger.info(
            "http_request",
            extra={
                "extra_data": {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                }
            },
        )
        return response
    finally:
        request_id_ctx.reset(tok_rid)
        tenant_id_ctx.reset(tok_tid)
        branch_id_ctx.reset(tok_bid)
        terminal_id_ctx.reset(tok_term)
