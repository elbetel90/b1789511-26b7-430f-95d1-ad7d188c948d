"""Exact money and virtual-calendar helpers for the returns policy."""

import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_CENT = Decimal("0.01")


def money(value):
    """Convert a decimal-like value to cents precision; binary floats are forbidden."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("money values must not be binary floats")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
        if not amount.is_finite():
            raise ValueError("money must be finite")
        return amount.quantize(_CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid money value: %r" % (value,)) from exc


def days_since(delivered_on, virtual_now):
    """Calendar days from delivery (day zero) to the supplied virtual date."""
    delivered = _date(delivered_on)
    now = _date(virtual_now)
    return (now - delivered).days


def _date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        raise TypeError("dates must be ISO strings or date objects")
    text = value.strip()
    try:
        if "T" in text:
            return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        return datetime.date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError("invalid ISO date: %r" % value) from exc


def anniversary(delivered_on):
    """Return the inclusive one-year defect-coverage anniversary.

    The marked Feb-29 default rolls to Feb-28 in a non-leap year.
    """
    day = _date(delivered_on)
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, day=28)
