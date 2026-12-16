"""Exact conversion between decimal currency and integer minor units."""

from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def decimal_amount(value):
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("money must not use binary floats")
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("money must be finite")
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def to_cents(value):
    return int(decimal_amount(value) * 100)


def from_cents(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("cents must be an integer")
    return (Decimal(value) / 100).quantize(CENT)


def format_money(value):
    return format(decimal_amount(value), ".2f")
