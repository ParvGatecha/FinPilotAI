"""Deterministic financial calculation helpers using decimal.Decimal."""

from decimal import ROUND_HALF_UP, Decimal

FOUR_DP = Decimal("0.0001")
TWO_DP = Decimal("0.01")


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert supported non-float inputs to Decimal deterministically.

    Float inputs are intentionally rejected to avoid IEEE-754 precision drift.
    """
    if isinstance(value, float):
        raise TypeError(
            "Float values are prohibited in financial calculations; use Decimal or str."
        )
    return value if isinstance(value, Decimal) else Decimal(str(value))


def round_money(value: Decimal | int | str, precision: Decimal = TWO_DP) -> Decimal:
    """Round monetary amount using deterministic ROUND_HALF_UP policy."""
    return to_decimal(value).quantize(precision, rounding=ROUND_HALF_UP)


def round_ledger(value: Decimal | int | str) -> Decimal:
    """Round internal ledger/tax intermediate amounts to 4 decimal places."""
    return to_decimal(value).quantize(FOUR_DP, rounding=ROUND_HALF_UP)
