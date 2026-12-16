"""Approval workflow adapters. No unsolicited team-chat posts are made."""

from .cents import to_cents

CHANNEL = "refund-approvals"


def request_approval(store, world, ticket_id, line_id, amount, reason, policy_version, context):
    key = "%s:%s:approval" % (ticket_id, line_id)
    existing = store.approval_by_key(key)
    if existing is not None:
        return existing
    response = world.call("teamchat_request_approval", {
        "amount": to_cents(amount),
        "reason": str(reason),
        "channel": CHANNEL,
        "subject": "%s (ticket %s)" % (context.get("order_id", "order"), ticket_id),
        "idempotency_key": key,
    })
    approval_id = response.get("approval_id") if isinstance(response, dict) else None
    if not approval_id:
        return response
    link = {
        "approval_id": approval_id,
        "ticket_id": str(ticket_id),
        "line_id": str(line_id),
        "amount": format_amount(amount),
        "action": context.get("action", "refund"),
        "policy_version": str(policy_version),
        "context": dict(context),
        "reason": str(reason),
        "status": "pending",
        "idempotency_key": key,
    }
    return store.save_approval_key(key, approval_id, link)


def get_approval(world, approval_id):
    return world.call("teamchat_get_approval", {"approval_id": str(approval_id)})


def format_amount(value):
    from .cents import decimal_amount
    return format(decimal_amount(value), ".2f")
