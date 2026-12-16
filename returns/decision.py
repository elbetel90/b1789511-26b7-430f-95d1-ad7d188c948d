"""Serializable, auditable result of a returns-policy evaluation."""

from dataclasses import dataclass, field
from decimal import Decimal

from .money import money

_NO_AMOUNT = {"hand_to_person", "ask_identifier", "decline", "no_return"}


@dataclass
class Decision:
    kind: str
    clauses: tuple
    amount: object = None
    needs_approval: bool = False
    policy_version: str = "1"
    exchange: bool = False
    exchange_amount: object = None
    fallback_amount: object = None
    free_label: bool = False
    reason: str = ""
    calculation: object = field(default_factory=dict)

    def __post_init__(self):
        self.clauses = tuple(self.clauses or ())
        if self.kind in _NO_AMOUNT and self.amount is not None:
            raise ValueError("%s decisions cannot contain an amount" % self.kind)
        if self.amount is not None:
            self.amount = money(self.amount)
            if self.amount < Decimal("0.00"):
                raise ValueError("amount cannot be negative")
        if self.exchange_amount is not None:
            self.exchange_amount = money(self.exchange_amount)
        if self.fallback_amount is not None:
            self.fallback_amount = money(self.fallback_amount)
        self.needs_approval = bool(self.needs_approval)
        self.exchange = bool(self.exchange)
        self.free_label = bool(self.free_label)

    def to_dict(self):
        result = {
            "kind": self.kind,
            "clauses": list(self.clauses),
            "needs_approval": self.needs_approval,
            "policy_version": self.policy_version,
            "exchange": self.exchange,
            "free_label": self.free_label,
        }
        if self.amount is not None:
            result["amount"] = format(self.amount, ".2f")
        if self.exchange_amount is not None:
            result["exchange_amount"] = format(self.exchange_amount, ".2f")
        if self.fallback_amount is not None:
            result["fallback_amount"] = format(self.fallback_amount, ".2f")
        if self.reason:
            result["reason"] = self.reason
        if self.calculation:
            result["calculation"] = self.calculation
        return result
