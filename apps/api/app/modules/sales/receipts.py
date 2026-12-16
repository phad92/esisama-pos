import hashlib
import re
import uuid
from datetime import datetime

from app.core.time import ensure_utc, to_utc_iso
from app.modules.sales.models import Return, Sale
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

RECEIPT_NUMBER_RE = re.compile(r"^[A-Z0-9]{2,8}-[A-Z0-9]{2,8}-\d{8}-\d{4,}$")
CREDIT_NOTE_RE = re.compile(r"^CN-[A-Z0-9]{2,8}-[A-Z0-9]{2,8}-\d{8}-\d{4,}$")
GENESIS_HASH = "0" * 64


def format_receipt_number(branch_code: str, terminal_code: str, dt_utc: datetime, seq: int) -> str:
    date_part = ensure_utc(dt_utc).strftime("%Y%m%d")
    return f"{branch_code}-{terminal_code}-{date_part}-{seq:04d}"


def format_credit_note_number(
    branch_code: str, terminal_code: str, dt_utc: datetime, seq: int
) -> str:
    date_part = ensure_utc(dt_utc).strftime("%Y%m%d")
    return f"CN-{branch_code}-{terminal_code}-{date_part}-{seq:04d}"


def compute_sale_row_hash(
    *,
    prev_hash: str,
    sale_id: uuid.UUID,
    receipt_number: str,
    terminal_seq: int,
    total_minor: int,
    completed_at_utc: datetime,
) -> str:
    payload = "|".join(
        [
            prev_hash,
            str(sale_id),
            receipt_number,
            str(terminal_seq),
            str(total_minor),
            to_utc_iso(completed_at_utc),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def allocate_next_terminal_receipt(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
    branch_code: str,
    terminal_code: str,
    completed_at_utc: datetime,
) -> tuple[str, int, str]:
    """Allocate next monotonic terminal_seq, daily receipt number, and previous hash."""
    last_sale = (
        await session.execute(
            select(Sale)
            .where(Sale.tenant_id == tenant_id, Sale.terminal_id == terminal_id)
            .order_by(Sale.terminal_seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    next_seq = (int(last_sale.terminal_seq) + 1) if last_sale else 1
    prev_hash = last_sale.row_hash if last_sale else GENESIS_HASH

    date_prefix = (
        f"{branch_code}-{terminal_code}-{ensure_utc(completed_at_utc).strftime('%Y%m%d')}-"
    )
    day_count = int(
        (
            await session.execute(
                select(func.count(Sale.id)).where(
                    Sale.tenant_id == tenant_id,
                    Sale.terminal_id == terminal_id,
                    Sale.receipt_number.like(f"{date_prefix}%"),
                )
            )
        ).scalar_one()
    )
    receipt_number = format_receipt_number(
        branch_code, terminal_code, completed_at_utc, day_count + 1
    )
    return receipt_number, next_seq, prev_hash


async def allocate_next_credit_note_number(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    terminal_id: uuid.UUID,
    branch_code: str,
    terminal_code: str,
    created_at_utc: datetime,
) -> str:
    date_prefix = (
        f"CN-{branch_code}-{terminal_code}-{ensure_utc(created_at_utc).strftime('%Y%m%d')}-"
    )
    day_count = int(
        (
            await session.execute(
                select(func.count(Return.id)).where(
                    Return.tenant_id == tenant_id,
                    Return.terminal_id == terminal_id,
                    Return.credit_note_number.like(f"{date_prefix}%"),
                )
            )
        ).scalar_one()
    )
    return format_credit_note_number(branch_code, terminal_code, created_at_utc, day_count + 1)
