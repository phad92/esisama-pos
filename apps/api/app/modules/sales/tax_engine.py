from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.core.money import round_half_up
from app.core.time import ensure_utc

TaxClass = Literal["standard", "zero-rate", "exempt"]


@dataclass(frozen=True, slots=True)
class TaxConfig:
    code: str
    nhil_bps: int
    getfund_bps: int
    vat_bps: int
    effective_from_utc: datetime | None = None
    effective_to_utc: datetime | None = None


GH_ACT_1151_DEFAULT_CONFIG = TaxConfig(
    code="GH_ACT_1151_2026",
    nhil_bps=250,
    getfund_bps=250,
    vat_bps=1500,
)


@dataclass(frozen=True, slots=True)
class TaxLineInput:
    unit_price_minor: int
    quantity: int
    discount_minor: int = 0
    tax_class: TaxClass = "standard"


@dataclass(frozen=True, slots=True)
class ReturnLineInput:
    unit_price_minor: int
    original_quantity: int
    return_quantity: int
    original_discount_minor: int = 0
    tax_class: TaxClass = "standard"


@dataclass(frozen=True, slots=True)
class TaxLineResult:
    subtotal_minor: int
    discount_minor: int
    net_minor: int
    nhil_minor: int
    getfund_minor: int
    vat_minor: int
    line_total_minor: int
    apportioned_order_discount_minor: int = 0


@dataclass(frozen=True, slots=True)
class BasketTaxResult:
    lines: list[TaxLineResult]
    subtotal_minor: int
    discount_minor: int
    net_minor: int
    nhil_minor: int
    getfund_minor: int
    vat_minor: int
    total_minor: int


def _assert_non_negative_int(value: int, label: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer in minor units, got {value}")


def select_effective_tax_config(configs: list[TaxConfig], at_utc: datetime) -> TaxConfig:
    """Select the most recently effective tax configuration at the given UTC timestamp."""
    target = ensure_utc(at_utc)
    matching: list[TaxConfig] = []
    for cfg in configs:
        start = (
            ensure_utc(cfg.effective_from_utc)
            if cfg.effective_from_utc
            else datetime.min.replace(tzinfo=target.tzinfo)
        )
        end = (
            ensure_utc(cfg.effective_to_utc)
            if cfg.effective_to_utc
            else datetime.max.replace(tzinfo=target.tzinfo)
        )
        if start <= target < end:
            matching.append(cfg)
    if not matching:
        raise ValueError(f"No effective tax configuration found for {target.isoformat()}")
    matching.sort(
        key=lambda c: (
            ensure_utc(c.effective_from_utc)
            if c.effective_from_utc
            else datetime.min.replace(tzinfo=target.tzinfo)
        ),
        reverse=True,
    )
    return matching[0]


def calculate_line_tax(
    item: TaxLineInput,
    prices_include_tax: bool,
    tax_config: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
    *,
    apportioned_order_discount_minor: int = 0,
) -> TaxLineResult:
    """
    Calculate Ghana Act 1151 tax and totals for one line in integer minor units (pesewas),
    using deterministic PER-LINE half-up rounding matching @esisama/tax-engine.
    """
    _assert_non_negative_int(item.unit_price_minor, "unit_price_minor")
    _assert_non_negative_int(item.quantity, "quantity")
    _assert_non_negative_int(item.discount_minor, "discount_minor")
    _assert_non_negative_int(apportioned_order_discount_minor, "apportioned_order_discount_minor")
    _assert_non_negative_int(tax_config.nhil_bps, "nhil_bps")
    _assert_non_negative_int(tax_config.getfund_bps, "getfund_bps")
    _assert_non_negative_int(tax_config.vat_bps, "vat_bps")

    subtotal_minor = item.unit_price_minor * item.quantity
    total_discount_minor = item.discount_minor + apportioned_order_discount_minor
    if total_discount_minor > subtotal_minor:
        raise ValueError(
            f"discount_minor ({total_discount_minor}) exceeds subtotal_minor ({subtotal_minor})"
        )

    taxable_base_input = subtotal_minor - total_discount_minor
    if item.tax_class != "standard" or taxable_base_input == 0:
        return TaxLineResult(
            subtotal_minor=subtotal_minor,
            discount_minor=total_discount_minor,
            net_minor=taxable_base_input,
            nhil_minor=0,
            getfund_minor=0,
            vat_minor=0,
            line_total_minor=taxable_base_input,
            apportioned_order_discount_minor=apportioned_order_discount_minor,
        )

    bps_denom = 10_000
    total_rate_bps = tax_config.nhil_bps + tax_config.getfund_bps + tax_config.vat_bps

    if prices_include_tax:
        approx_net = round_half_up(taxable_base_input * bps_denom, bps_denom + total_rate_bps)
        nhil_minor = round_half_up(approx_net * tax_config.nhil_bps, bps_denom)
        getfund_minor = round_half_up(approx_net * tax_config.getfund_bps, bps_denom)
        vat_minor = round_half_up(approx_net * tax_config.vat_bps, bps_denom)
        net_minor = taxable_base_input - nhil_minor - getfund_minor - vat_minor
        return TaxLineResult(
            subtotal_minor=subtotal_minor,
            discount_minor=total_discount_minor,
            net_minor=net_minor,
            nhil_minor=nhil_minor,
            getfund_minor=getfund_minor,
            vat_minor=vat_minor,
            line_total_minor=taxable_base_input,
            apportioned_order_discount_minor=apportioned_order_discount_minor,
        )

    net_minor = taxable_base_input
    nhil_minor = round_half_up(net_minor * tax_config.nhil_bps, bps_denom)
    getfund_minor = round_half_up(net_minor * tax_config.getfund_bps, bps_denom)
    vat_minor = round_half_up(net_minor * tax_config.vat_bps, bps_denom)
    line_total_minor = net_minor + nhil_minor + getfund_minor + vat_minor
    return TaxLineResult(
        subtotal_minor=subtotal_minor,
        discount_minor=total_discount_minor,
        net_minor=net_minor,
        nhil_minor=nhil_minor,
        getfund_minor=getfund_minor,
        vat_minor=vat_minor,
        line_total_minor=line_total_minor,
        apportioned_order_discount_minor=apportioned_order_discount_minor,
    )


def _apportion_order_discount(
    post_line_discounts: list[int],
    order_discount_minor: int,
) -> list[int]:
    _assert_non_negative_int(order_discount_minor, "order_discount_minor")
    allocations = [0] * len(post_line_discounts)
    if order_discount_minor == 0:
        return allocations

    total_base = sum(post_line_discounts)
    if order_discount_minor > total_base:
        raise ValueError(
            f"order_discount_minor ({order_discount_minor}) exceeds subtotal ({total_base})"
        )
    if total_base == 0:
        return allocations

    remainders: list[tuple[int, int]] = []
    allocated_sum = 0
    for idx, base in enumerate(post_line_discounts):
        if base == 0:
            remainders.append((idx, -1))
            continue
        product = order_discount_minor * base
        floor_share = product // total_base
        allocations[idx] = floor_share
        allocated_sum += floor_share
        remainders.append((idx, product % total_base))

    leftover = order_discount_minor - allocated_sum
    remainders.sort(key=lambda entry: (-entry[1], entry[0]))
    for idx, rem in remainders:
        if leftover <= 0:
            break
        if rem < 0:
            continue
        allocations[idx] += 1
        leftover -= 1

    return allocations


def calculate_basket_tax(
    inputs: list[TaxLineInput],
    prices_include_tax: bool,
    *,
    order_discount_minor: int = 0,
    tax_config: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
) -> BasketTaxResult:
    """Calculate per-line and basket taxes with largest-remainder order discount split."""
    post_line_discounts: list[int] = []
    for item in inputs:
        _assert_non_negative_int(item.unit_price_minor, "unit_price_minor")
        _assert_non_negative_int(item.quantity, "quantity")
        _assert_non_negative_int(item.discount_minor, "discount_minor")
        subtotal = item.unit_price_minor * item.quantity
        if item.discount_minor > subtotal:
            raise ValueError(
                f"discount_minor ({item.discount_minor}) cannot exceed subtotal_minor ({subtotal})"
            )
        post_line_discounts.append(subtotal - item.discount_minor)

    order_shares = _apportion_order_discount(post_line_discounts, order_discount_minor)
    lines = [
        calculate_line_tax(
            item,
            prices_include_tax,
            tax_config,
            apportioned_order_discount_minor=order_shares[idx],
        )
        for idx, item in enumerate(inputs)
    ]
    return _aggregate_lines(lines)


def calculate_return_line_tax(
    item: ReturnLineInput,
    prices_include_tax: bool,
    tax_config: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
) -> TaxLineResult:
    _assert_non_negative_int(item.unit_price_minor, "unit_price_minor")
    _assert_non_negative_int(item.original_quantity, "original_quantity")
    _assert_non_negative_int(item.return_quantity, "return_quantity")
    if item.original_quantity == 0 or item.return_quantity > item.original_quantity:
        raise ValueError(
            f"Invalid return_quantity ({item.return_quantity}) "
            f"for original_quantity ({item.original_quantity})"
        )
    _assert_non_negative_int(item.original_discount_minor, "original_discount_minor")

    proportional_discount = round_half_up(
        item.original_discount_minor * item.return_quantity,
        item.original_quantity,
    )
    return calculate_line_tax(
        TaxLineInput(
            unit_price_minor=item.unit_price_minor,
            quantity=item.return_quantity,
            discount_minor=proportional_discount,
            tax_class=item.tax_class,
        ),
        prices_include_tax,
        tax_config,
    )


def calculate_return_basket_tax(
    inputs: list[ReturnLineInput],
    prices_include_tax: bool,
    tax_config: TaxConfig = GH_ACT_1151_DEFAULT_CONFIG,
) -> BasketTaxResult:
    lines = [calculate_return_line_tax(item, prices_include_tax, tax_config) for item in inputs]
    return _aggregate_lines(lines)


def _aggregate_lines(lines: list[TaxLineResult]) -> BasketTaxResult:
    return BasketTaxResult(
        lines=lines,
        subtotal_minor=sum(line.subtotal_minor for line in lines),
        discount_minor=sum(line.discount_minor for line in lines),
        net_minor=sum(line.net_minor for line in lines),
        nhil_minor=sum(line.nhil_minor for line in lines),
        getfund_minor=sum(line.getfund_minor for line in lines),
        vat_minor=sum(line.vat_minor for line in lines),
        total_minor=sum(line.line_total_minor for line in lines),
    )
