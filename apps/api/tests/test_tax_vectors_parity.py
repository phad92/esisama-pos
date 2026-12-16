import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from app.core.money import decimal_to_minor, minor_to_decimal
from app.core.uuidv7 import is_valid_uuidv7, uuid7
from app.modules.sales.tax_engine import (
    ReturnLineInput,
    TaxConfig,
    TaxLineInput,
    calculate_basket_tax,
    calculate_return_basket_tax,
    select_effective_tax_config,
)

VECTORS_PATH = (
    Path(__file__).resolve().parents[3] / "packages" / "test-vectors" / "tax-pricing-vectors.json"
)


def _load_vectors() -> list[dict[str, Any]]:
    raw = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
    vectors: list[dict[str, Any]] = raw["vectors"]
    assert len(vectors) >= 25, f"Expected >= 25 tax vectors, got {len(vectors)}"
    return vectors


VECTORS = _load_vectors()


@pytest.mark.parametrize("vector", VECTORS, ids=[v["id"] for v in VECTORS])
def test_cross_language_tax_vector_parity(vector: dict[str, Any]) -> None:
    """Validate 100% of shared JSON test vectors match Python tax engine to the exact pesewa."""
    tc_raw = vector["tax_config"]
    tax_cfg = TaxConfig(
        code=tc_raw["code"],
        nhil_bps=int(tc_raw["nhil_bps"]),
        getfund_bps=int(tc_raw["getfund_bps"]),
        vat_bps=int(tc_raw["vat_bps"]),
    )
    prices_include_tax = bool(vector["prices_include_tax"])

    if vector["mode"] == "sale":
        items = [
            TaxLineInput(
                unit_price_minor=int(it["unit_price_minor"]),
                quantity=int(it["quantity"]),
                discount_minor=int(it.get("discount_minor", 0)),
                tax_class=it.get("tax_class", "standard"),
            )
            for it in vector["items"]
        ]
        result = calculate_basket_tax(
            items,
            prices_include_tax,
            order_discount_minor=int(vector.get("order_discount_minor", 0)),
            tax_config=tax_cfg,
        )
    elif vector["mode"] == "return":
        ret_items = [
            ReturnLineInput(
                unit_price_minor=int(it["unit_price_minor"]),
                original_quantity=int(it["original_quantity"]),
                return_quantity=int(it["return_quantity"]),
                original_discount_minor=int(it.get("original_discount_minor", 0)),
                tax_class=it.get("tax_class", "standard"),
            )
            for it in vector["items"]
        ]
        result = calculate_return_basket_tax(ret_items, prices_include_tax, tax_cfg)
    else:
        pytest.fail(f"Unknown vector mode: {vector['mode']}")

    exp = vector["expected"]
    assert len(result.lines) == len(exp["lines"])
    for actual_line, exp_line in zip(result.lines, exp["lines"], strict=True):
        assert actual_line.subtotal_minor == exp_line["subtotal_minor"]
        assert actual_line.discount_minor == exp_line["discount_minor"]
        assert actual_line.net_minor == exp_line["net_minor"]
        assert actual_line.nhil_minor == exp_line["nhil_minor"]
        assert actual_line.getfund_minor == exp_line["getfund_minor"]
        assert actual_line.vat_minor == exp_line["vat_minor"]
        assert actual_line.line_total_minor == exp_line["line_total_minor"]
        # Exact invariant: net + nhil + getfund + vat == line_total
        assert (
            actual_line.net_minor
            + actual_line.nhil_minor
            + actual_line.getfund_minor
            + actual_line.vat_minor
            == actual_line.line_total_minor
        )

    assert result.subtotal_minor == exp["subtotal_minor"]
    assert result.discount_minor == exp["discount_minor"]
    assert result.net_minor == exp["net_minor"]
    assert result.nhil_minor == exp["nhil_minor"]
    assert result.getfund_minor == exp["getfund_minor"]
    assert result.vat_minor == exp["vat_minor"]
    assert result.total_minor == exp["total_minor"]


def test_effective_dated_tax_config_selection() -> None:
    old_cfg = TaxConfig(
        code="GH_OLD",
        nhil_bps=250,
        getfund_bps=250,
        vat_bps=1250,
        effective_from_utc=datetime(2024, 1, 1, tzinfo=UTC),
        effective_to_utc=datetime(2026, 1, 1, tzinfo=UTC),
    )
    new_cfg = TaxConfig(
        code="GH_ACT_1151_2026",
        nhil_bps=250,
        getfund_bps=250,
        vat_bps=1500,
        effective_from_utc=datetime(2026, 1, 1, tzinfo=UTC),
        effective_to_utc=None,
    )
    assert (
        select_effective_tax_config([old_cfg, new_cfg], datetime(2025, 6, 1, tzinfo=UTC)).code
        == "GH_OLD"
    )
    assert (
        select_effective_tax_config([old_cfg, new_cfg], datetime(2026, 1, 1, tzinfo=UTC)).code
        == "GH_ACT_1151_2026"
    )


def test_uuidv7_rfc9562_monotonic_ordering() -> None:
    generated = [uuid7() for _ in range(10_000)]
    for uid in generated:
        assert is_valid_uuidv7(uid)
    for prev, curr in zip(generated, generated[1:], strict=False):
        assert str(prev) < str(curr)


def test_money_forbids_binary_float() -> None:
    assert minor_to_decimal(1999) == Decimal("19.99")
    assert decimal_to_minor(Decimal("19.99")) == 1999
    with pytest.raises(TypeError):
        decimal_to_minor(19.99)  # type: ignore[arg-type]
