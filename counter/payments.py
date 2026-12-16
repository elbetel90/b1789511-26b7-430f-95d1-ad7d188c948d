"""Idempotent adapters for the world's payment and fulfilment operations."""

import json

from .cents import to_cents


def _effect_call(store, world, ticket_id, line_id, action, operation, arguments, amount=None):
    key = "%s:%s:%s" % (ticket_id, line_id, action)
    existing = store.effect(key)
    if existing is not None:
        result = existing.get("result")
        try:
            return json.loads(result) if isinstance(result, str) else result
        except (TypeError, ValueError):
            return result or {"ok": True, "duplicate": True}
    payload = dict(arguments)
    payload["idempotency_key"] = key
    result = world.call(operation, payload)
    store.add_effect(key, amount, action, result)
    return result


def refund(store, world, ticket_id, line_id, amount, context):
    return _effect_call(store, world, ticket_id, line_id, "refund", "payments_refund", {
        "amount": to_cents(amount),
        "reason": str(context.get("reason") or "Returns policy refund"),
        "line_id": str(line_id),
        "order_id": str(context["order_id"]),
    }, amount=to_cents(amount))


def credit(store, world, ticket_id, line_id, amount, context):
    return _effect_call(store, world, ticket_id, line_id, "credit", "payments_credit", {
        "amount": to_cents(amount),
        "reason": str(context.get("reason") or "Returns policy store credit"),
        "line_id": str(line_id),
        "customer": str(context["customer"]),
        "order_id": str(context["order_id"]),
    }, amount=to_cents(amount))


def label(store, world, ticket_id, line_id, context, free):
    return _effect_call(store, world, ticket_id, line_id, "label", "payments_label", {
        "free": bool(free),
        "line_id": str(line_id),
        "order_id": str(context["order_id"]),
    })


def replacement(store, world, ticket_id, line_id, context):
    return _effect_call(store, world, ticket_id, line_id, "replacement", "payments_replacement", {
        "line_id": str(line_id),
        "order_id": str(context["order_id"]),
    })


def exchange(store, world, ticket_id, line_id, sku, context):
    return _effect_call(store, world, ticket_id, line_id, "exchange", "payments_exchange", {
        "sku": str(sku),
        "line_id": str(line_id),
        "order_id": str(context["order_id"]),
    })
