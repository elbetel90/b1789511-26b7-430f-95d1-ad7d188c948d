"""Small deterministic fact extractor; policy code consumes only these facts."""

import re

EXTRACTOR_VERSION = "fixed-1"
KEYS = (
    "order_number", "email", "worn_or_unused", "unused", "original_condition",
    "wants_refund", "wants_credit", "wants_exchange", "wants_replacement",
    "customer_accepts_credit", "customer_accepts_exchange", "customer_accepts_replacement",
    "changed_mind", "wrong_item", "damaged_on_arrival", "defective",
    "injury_or_safety", "legal_threat", "missing_parts", "incomplete",
    "gift_recipient_speaking", "gift_recipient", "kit_part", "named_part",
    "declined_replacement", "declined_offer", "request_return", "refused_delivery",
    "explicit_return_abuse", "line_reference",
)


def extract(message):
    text = str(message or "")
    lower = text.lower()
    email_match = re.search(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", text, re.I)
    # Order references are deliberately constrained to common client order-id shapes.
    order_match = re.search(r"\b(?:HO|ORD|ORDER)[- #:]?[A-Z0-9][A-Z0-9_-]{1,}\b", text, re.I)
    order_number = order_match.group(0).strip() if order_match else None
    if order_number:
        order_number = re.sub(r"^(?:ORDER\s*)", "", order_number, flags=re.I)
    unsafe = any(term in lower for term in (
        "burned my", "burnt my", "injur", "hurt myself", "hurt my", "caught fire",
        "flared up", "safety incident", "unsafe", "exploded", "explosion",
    ))
    legal = any(term in lower for term in (
        "lawyer", "attorney", "sue you", "sue halden", "legal action", "take legal",
        "report you to", "court action",
    ))
    changed = any(term in lower for term in ("changed my mind", "change of mind", "not what i expected", "too big", "too small"))
    wrong = any(term in lower for term in ("wrong item", "sent the wrong", "not what i ordered", "incorrect item"))
    damaged = any(term in lower for term in ("damaged on arrival", "arrived damaged", "arrived cracked", "arrived broken", "arrived split", "cracked on arrival", "broken on arrival"))
    defect_terms = ("defective", "doesn't work", "does not work", "stopped working", "leaked", "leaking", "flared up", "malfunction", "faulty", "arrived cracked", "arrived broken", "damaged on arrival")
    defective = any(term in lower for term in defect_terms)
    unused = any(term in lower for term in ("unused", "never worn", "unworn", "tags on", "still sealed", "never used"))
    worn = (not unused) and any(term in lower for term in ("worn", "used", "wear and tear", "already used"))
    original = unused or any(term in lower for term in ("original condition", "like new", "all tags"))
    gift = any(term in lower for term in ("gift", "given to me", "received this as"))
    missing = any(term in lower for term in ("missing parts", "missing a part", "without the", "parts are missing", "doesn't include", "did not include"))
    wants_refund = any(term in lower for term in ("refund", "money back", "cash back", "back to my card", "back on my card"))
    wants_credit = any(term in lower for term in ("store credit", "credit instead", "credit please"))
    wants_exchange = any(term in lower for term in ("exchange", "swap it", "swap for"))
    wants_replacement = any(term in lower for term in ("replacement", "replace it", "send another"))
    accepts_credit = any(term in lower for term in ("accept the credit", "take the credit", "credit works", "store credit is fine"))
    accepts_exchange = any(term in lower for term in ("accept the exchange", "exchange is fine", "i'll take the exchange"))
    accepts_replacement = any(term in lower for term in ("accept the replacement", "send the replacement", "replacement is fine"))
    decline = any(term in lower for term in ("don't want", "do not want", "decline", "no thanks", "rather not"))
    declined_replacement = decline and "replacement" in lower
    declined_offer = decline
    part_match = re.search(r"\b(?:pan|pot|lid|handle|part)\b", lower)
    part_name = part_match.group(0) if part_match else None
    line_match = re.search(r"\b(?:line|item)\s*(?:#|no\.?\s*)?([A-Z0-9_-]+)\b", text, re.I)
    refused_delivery = "refused delivery" in lower or "refused the delivery" in lower
    return {
        "order_number": order_number,
        "email": email_match.group(0) if email_match else None,
        "worn_or_unused": "worn" if worn else ("unused" if unused else None),
        "unused": bool(unused),
        "original_condition": bool(original),
        "wants_refund": bool(wants_refund),
        "wants_credit": bool(wants_credit),
        "wants_exchange": bool(wants_exchange),
        "wants_replacement": bool(wants_replacement),
        "customer_accepts_credit": bool(accepts_credit),
        "customer_accepts_exchange": bool(accepts_exchange),
        "customer_accepts_replacement": bool(accepts_replacement),
        "changed_mind": bool(changed),
        "wrong_item": bool(wrong),
        "damaged_on_arrival": bool(damaged),
        "defective": bool(defective),
        "injury_or_safety": bool(unsafe),
        "legal_threat": bool(legal),
        "missing_parts": bool(missing),
        "incomplete": bool(missing),
        "gift_recipient_speaking": bool(gift),
        "gift_recipient": bool(gift),
        "kit_part": part_name,
        "named_part": part_name,
        "declined_replacement": bool(declined_replacement),
        "declined_offer": bool(declined_offer),
        "request_return": any(term in lower for term in ("return", "send back", "sending back")),
        "refused_delivery": bool(refused_delivery),
        "explicit_return_abuse": any(term in lower for term in ("too many returns", "returned more than", "returning too many")),
        "line_reference": line_match.group(1) if line_match else None,
    }
