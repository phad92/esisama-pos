import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app import db_registry as _db_registry  # noqa: F401
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import (
    AppError,
    app_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import configure_logging
from app.core.middleware import request_context_middleware
from app.modules.audit.router import router as audit_router
from app.modules.branches.router import router as branches_router
from app.modules.cash_management.router import router as cash_router
from app.modules.catalogue.router import router as catalogue_router
from app.modules.fiscalisation.router import router as fiscal_router
from app.modules.health.router import router as health_router
from app.modules.identity.router import router as identity_router
from app.modules.inventory.router import router as inventory_router
from app.modules.onboarding.email_outbox import run_email_outbox_worker
from app.modules.onboarding.router import router as onboarding_router
from app.modules.payments.router import router as payments_router
from app.modules.platform.router import router as platform_router
from app.modules.reporting.router import router as reporting_router
from app.modules.sales.router import router as sales_router
from app.modules.subscriptions.router import router as subscriptions_router
from app.modules.synchronisation.router import router as sync_router
from app.modules.tenancy.router import router as tenancy_router

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop_event = asyncio.Event()
    worker_task: asyncio.Task[None] | None = None
    if settings.email_outbox_worker_enabled and settings.app_env != "test":
        worker_task = asyncio.create_task(run_email_outbox_worker(stop_event))
    try:
        yield
    finally:
        if worker_task is not None:
            stop_event.set()
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        await get_engine().dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="Esisama Standalone POS API",
        version="1.0.0",
        docs_url="/api/v1/docs",
        openapi_url="/api/v1/openapi.json",
        redoc_url="/api/v1/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.middleware("http")(request_context_middleware)

    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(health_router)
    v1.include_router(identity_router)
    v1.include_router(tenancy_router)
    v1.include_router(branches_router)
    v1.include_router(catalogue_router)
    v1.include_router(inventory_router)
    v1.include_router(cash_router)
    v1.include_router(sales_router)
    v1.include_router(payments_router)
    v1.include_router(fiscal_router)
    v1.include_router(subscriptions_router)
    v1.include_router(sync_router)
    v1.include_router(reporting_router)
    v1.include_router(audit_router)
    v1.include_router(onboarding_router)
    v1.include_router(platform_router)

    app.include_router(v1)
    return app


app = create_app()


def run() -> None:
    """Run the API server using SelectorEventLoop on Windows for async psycopg compatibility."""
    host = os.getenv("API_HOST", "127.0.0.1")
    port = int(os.getenv("API_PORT", "8000"))
    config = uvicorn.Config(app, host=host, port=port, loop="none")
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    run()
