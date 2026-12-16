from decimal import ROUND_HALF_UP, Decimal

PESEWAS_PER_GHS = 100
_TWO_PLACES = Decimal("0.01")


def round_half_up(numerator: int, denominator: int) -> int:
    """Deterministic pesewa half-up integer division matching TypeScript @esisama/tax-engine."""
    if numerator < 0:
        raise ValueError(f"numerator must be non-negative, got {numerator}")
    if denominator <= 0:
        raise ValueError(f"denominator must be positive, got {denominator}")
    return (numerator * 2 + denominator) // (2 * denominator)


def minor_to_decimal(minor: int) -> Decimal:
    """Convert integer pesewas to exact Decimal GHS (2 decimal places)."""
    return (Decimal(minor) / Decimal(PESEWAS_PER_GHS)).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def decimal_to_minor(amount: Decimal) -> int:
    """Convert Decimal GHS to integer pesewas with half-up rounding."""
    if isinstance(amount, float):
        raise TypeError("Binary float is forbidden for monetary values; use Decimal or int minor")
    scaled = (Decimal(amount) * Decimal(PESEWAS_PER_GHS)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return int(scaled)
