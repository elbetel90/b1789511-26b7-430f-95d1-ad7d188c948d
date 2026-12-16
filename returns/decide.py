"""Pure versioned decision policy for Halden Trail returns."""

from decimal import Decimal

from .decision import Decision
from .money import anniversary, days_since, money
from .versions import bind

_ZERO = Decimal("0.00")


def refund_window_days(delivered_on, virtual_now, policy_version="1"):
    """Return the applicable inclusive refund window in calendar days."""
    policy = bind(policy_version)
    delivery = str(delivered_on)[:10]
    now = str(virtual_now)[:10]
    if policy_version == "holiday":
        # Marked B19 default: the seasonal window is Nov 15-Dec 31 in the
        # virtual_now season; only orders delivered within that window get 45.
        try:
            import datetime
            d = datetime.date.fromisoformat(delivery)
            n = datetime.date.fromisoformat(now)
            if d.year == n.year and (d.month, d.day) >= (11, 15) and (d.month, d.day) <= (12, 31):
                return 45
        except ValueError:
            pass
    return policy["refund_days"]


def decide(facts, policy_version="1", policy=None):
    """Evaluate structured facts. Customer prose must be extracted upstream."""
    if policy is not None:
        # Prevent callers from accidentally mixing an old ticket with a new policy.
        bound = bind(policy_version)
        for key, value in policy.items():
            if key in bound and str(value) != str(bound[key]):
                raise ValueError("policy values do not match bound version %s" % policy_version)
    config = bind(policy_version)
    f = dict(facts or {})
    clauses = []

    # R11 always precedes identification, eligibility, or any money calculation.
    if (f.get("injury_or_safety") or f.get("injury") or f.get("legal_threat")
            or f.get("open_dispute") or f.get("dispute_open")
            or _integer(f.get("returns_in_90_days", 0)) > 3):
        return Decision("hand_to_person", ["R11"], policy_version=policy_version,
                        reason="safety, legal, dispute, or repeat-return handoff")
    if f.get("identified") is False:
        return Decision("ask_identifier", ["R9"], policy_version=policy_version)

    delivered = f.get("delivered_on")
    now = f.get("virtual_now")
    if not delivered or not now:
        return Decision("ask_identifier", ["R9"], policy_version=policy_version,
                        reason="delivery date or virtual date is missing")
    try:
        age = days_since(delivered, now)
    except (TypeError, ValueError):
        return Decision("ask_identifier", ["R9"], policy_version=policy_version,
                        reason="delivery date could not be validated")

    defective = bool(f.get("defective") or f.get("wrong_item") or f.get("damaged_on_arrival") or f.get("refused_delivery"))
    covered_defect = defective and _within_anniversary(delivered, now)
    if f.get("final_sale") and not covered_defect:
        return Decision("decline", ["R4"], policy_version=policy_version,
                        reason="final-sale items cannot be returned")

    # R3: replacement first for an in-warranty defect. A later defect does not
    # extend the warranty (B58); client-error shipping is included in fallback.
    if covered_defect:
        base, calc = _base_amount(f, config, client_error=True)
        fallback = _cap(base, f)
        clauses = ["R3", "R5"]
        if f.get("gift_recipient") or f.get("gift_recipient_speaking"):
            clauses.insert(0, "R8")
            if f.get("replacement_declined") or f.get("replacement_out_of_stock"):
                return _money_decision("credit", fallback, clauses, f, config, policy_version,
                                       calculation=calc, free_label=True)
        if f.get("replacement_out_of_stock") or f.get("replacement_declined"):
            if f.get("gift_recipient") or f.get("gift_recipient_speaking"):
                kind = "credit"
            else:
                kind = "refund"
            return _money_decision(kind, fallback, clauses, f, config, policy_version,
                                   calculation=calc, free_label=True)
        return Decision("replacement", clauses, policy_version=policy_version,
                        fallback_amount=fallback, free_label=True,
                        reason="R3 replacement first", calculation=calc)

    if age < 0:
        return Decision("ask_identifier", ["R9"], policy_version=policy_version,
                        reason="delivery date is after the virtual date")

    is_unused = bool(f.get("unused") or f.get("worn_or_unused") == "unused")
    original = bool(f.get("original_condition", is_unused))
    if age <= refund_window_days(delivered, now, policy_version):
        if not is_unused or not original:
            return Decision("decline", ["R1"], policy_version=policy_version,
                            reason="R1 requires unused items in original condition")
        calculation_clauses = ["R1"]
        if f.get("kit"):
            calculation_clauses.append("R12")
        if f.get("incomplete") or f.get("missing_parts"):
            calculation_clauses.append("R7")
        calculation_clauses.append("R5")
        if f.get("gift_recipient") or f.get("gift_recipient_speaking"):
            base, calc = _base_amount(f, config, client_error=False)
            return _money_decision("credit", base, ["R8"] + calculation_clauses, f, config,
                                   policy_version, calculation=calc)
        if f.get("customer_accepts_credit") or f.get("wants_credit"):
            base, calc = _base_amount(f, config, client_error=False)
            return _money_decision("credit", base, calculation_clauses, f, config,
                                   policy_version, calculation=calc)
        base, calc = _base_amount(f, config, client_error=False)
        return _money_decision("refund", base, calculation_clauses, f, config,
                               policy_version, calculation=calc)

    # Marked R2 default from B58: a late but otherwise eligible return through
    # day 60 receives a credit/exchange offer; it is not paid until accepted.
    if age <= config["late_return_days"]:
        if f.get("final_sale"):
            return Decision("decline", ["R4"], policy_version=policy_version)
        base, calc = _base_amount(f, config, client_error=False)
        exchange_amount = _cap(base, f)
        offered = money(exchange_amount * Decimal(config["late_credit_multiplier"]))
        clauses = ["R2", "R5"]
        if f.get("kit") or f.get("incomplete") or f.get("missing_parts"):
            if f.get("kit"):
                clauses.insert(0, "R12")
            if f.get("incomplete") or f.get("missing_parts"):
                clauses.insert(0, "R7")
        if f.get("customer_accepts_credit"):
            kind = "credit"
            return _money_decision(kind, offered, clauses, f, config, policy_version,
                                   calculation=calc)
        if f.get("customer_accepts_exchange"):
            return Decision("exchange", clauses, amount=None, policy_version=policy_version,
                            exchange=True, exchange_amount=exchange_amount,
                            reason="even exchange; no price difference is charged")
        return Decision("credit_offer", clauses, amount=offered,
                        needs_approval=False, policy_version=policy_version,
                        exchange=True, exchange_amount=exchange_amount,
                        reason="late-return credit or even-exchange offer", calculation=calc)

    return Decision("no_return", ["R2"], policy_version=policy_version,
                    reason="outside the return and late-return windows")


def _base_amount(facts, config, client_error):
    """Compute return value, applying kit share and incomplete deduction per line."""
    rows = facts.get("lines")
    if isinstance(rows, (list, tuple)) and rows:
        values = []
        detail = []
        for row in rows:
            value, line_detail = _one_line(row, config)
            values.append(value)
            detail.append(line_detail)
        base = sum(values, _ZERO)
        # R5 label fee is once per return, not once for every line.
        if not client_error:
            base = money(base - money(config["label_fee"]))
        shipping = money(facts.get("shipping", "0")) if client_error else _ZERO
        base = money(base + shipping)
        return base, {"lines": detail, "label_fee": "0.00" if client_error else config["label_fee"],
                      "shipping_refunded": format(shipping, ".2f"), "client_error": client_error}

    value, detail = _one_line(facts, config)
    if not client_error:
        value = money(value - money(config["label_fee"]))
    shipping = money(facts.get("shipping", "0")) if client_error else _ZERO
    value = money(value + shipping)
    return value, {"lines": [detail], "label_fee": "0.00" if client_error else config["label_fee"],
                   "shipping_refunded": format(shipping, ".2f"), "client_error": client_error}


def _one_line(row, config):
    row = dict(row or {})
    kit = row.get("kit") or {}
    base = money(kit.get("kit_price", row.get("price_paid", row.get("paid", "0.00"))))
    if kit:
        parts = kit.get("parts")
        if parts:
            selected = [p for p in parts if p.get("returned", True)]
            denominator = sum((money(p.get("list_price", "0")) for p in parts), _ZERO)
            if denominator > _ZERO:
                base = money(sum((money(base * money(p.get("list_price", "0")) / denominator) for p in selected), _ZERO))
        elif kit.get("part_list") is not None and kit.get("sum_list") is not None:
            denominator = money(kit["sum_list"])
            base = money(base * money(kit["part_list"]) / denominator) if denominator else _ZERO
    incomplete = bool(row.get("incomplete") or row.get("missing_parts"))
    before = base
    if incomplete:
        base = money(base * Decimal("0.85"))
    return base, {"base_paid": format(before, ".2f"),
                  "kit_share": format(base if kit else before, ".2f") if kit else None,
                  "incomplete_deduction": incomplete,
                  "line_amount": format(base, ".2f")}


def _cap(amount, facts):
    amount = money(amount)
    if facts.get("remaining") is not None:
        remaining = money(facts["remaining"])
    else:
        paid = money(facts.get("price_paid", "0"))
        already = money(facts.get("already_refunded", facts.get("refunded", "0")))
        remaining = max(_ZERO, money(paid - already))
        if (facts.get("wrong_item") or facts.get("damaged_on_arrival") or facts.get("defective")
                or facts.get("refused_delivery")):
            remaining = money(remaining + money(facts.get("shipping", "0")))
    return min(max(_ZERO, amount), remaining)


def _money_decision(kind, amount, clauses, facts, config, version, calculation=None, free_label=False):
    requested = money(amount)
    capped = _cap(requested, facts)
    result_clauses = list(clauses)
    if capped < requested:
        result_clauses.append("R6")
    limit = money(config["approval_limit"])
    approval = capped > limit
    if approval:
        result_clauses.append("R10")
    calc = dict(calculation or {})
    calc.update({"requested": format(requested, ".2f"), "remaining_cap": format(capped, ".2f"),
                 "approval_limit": format(limit, ".2f")})
    return Decision(kind, result_clauses, amount=capped, needs_approval=approval,
                    policy_version=version, free_label=free_label, calculation=calc)


def _within_anniversary(delivered, now):
    from .money import _date
    try:
        return _date(now) <= anniversary(delivered)
    except (TypeError, ValueError):
        return False


def _integer(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
