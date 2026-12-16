"""Plain customer-facing replies; rule ids are always visible."""

SIGNATURE = "Halden Trail Support"


def render(decision):
    kind = decision.kind
    clauses = tuple(decision.clauses or ())
    prefix = " and ".join(clauses) if clauses else "Returns policy"
    if kind == "hand_to_person":
        body = "%s: A person will take a look and help you with this." % prefix
    elif kind == "ask_identifier":
        body = "%s: Please reply with your order number or the email used for the purchase." % prefix
    elif kind == "decline":
        body = "%s: The final sale items cannot be returned unless defective." % prefix
    elif kind == "no_return":
        body = "%s: This return is outside the applicable return window." % prefix
    elif kind == "credit_offer":
        amount = _price(decision.amount)
        body = "%s: The late-return option is store credit of %s, or an even exchange." % (prefix, amount)
    elif kind == "replacement":
        body = "%s: The item is covered, and we will send a replacement first." % prefix
    elif kind == "exchange":
        body = "%s: We can arrange an even exchange with no extra charge." % prefix
    elif kind == "credit":
        body = "%s: We will issue %s in store credit." % (prefix, _price(decision.amount))
    elif kind == "refund":
        body = "%s: We will refund %s to your original payment method." % (prefix, _price(decision.amount))
    else:
        body = "%s: We have received your return request." % prefix
    return body + "\n" + SIGNATURE


def _price(value):
    return "$%s" % format(value, ".2f")
