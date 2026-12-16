import pytest
from alembic import command
from app.core.db import get_engine
from httpx import AsyncClient

from tests.conftest import get_alembic_config


@pytest.mark.asyncio
async def test_health_endpoints_and_alembic_downgrade_upgrade_roundtrip(
    client: AsyncClient,
) -> None:
    live = await client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["data"]["status"] == "alive"

    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["data"]["database"] == "connected"

    compat_ok = await client.get(
        "/health/compatibility",
        headers={"X-Esisama-Client-Version": "1.0.0"},
    )
    assert compat_ok.status_code == 200
    assert compat_ok.json()["data"]["status"] == "SUPPORTED"

    compat_old = await client.get(
        "/health/compatibility",
        headers={"X-Esisama-Client-Version": "0.1.0"},
    )
    assert compat_old.status_code == 200
    assert compat_old.json()["data"]["status"] == "UNSUPPORTED"

    # Dispose async engine connections before synchronous Alembic downgrade/upgrade test
    await get_engine().dispose()
    cfg = get_alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
