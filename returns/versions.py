"""Versioned policy defaults. These values encode marked client defaults."""

POLICIES = {
    "1": {
        "refund_days": 30,
        "late_return_days": 60,
        "approval_limit": "250.00",
        "label_fee": "8.00",
        "late_credit_multiplier": "1.00",
        "extractor_version": "fixed-1",
        "feb29_rollover": "feb28",
    },
    "holiday": {
        "refund_days": 30,
        "late_return_days": 60,
        "approval_limit": "150.00",
        "label_fee": "8.00",
        "late_credit_multiplier": "1.10",
        "extractor_version": "fixed-1",
        "feb29_rollover": "feb28",
    },
}


def bind(version="1"):
    """Return a fresh policy mapping; unknown versions fail closed."""
    key = str(version or "1")
    if key not in POLICIES:
        raise ValueError("unknown returns policy version: %s" % key)
    return dict(POLICIES[key])
