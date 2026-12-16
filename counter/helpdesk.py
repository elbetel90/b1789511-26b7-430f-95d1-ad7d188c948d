"""Help-desk operations with bounded, idempotent 503 retries."""

import hashlib
import time

from .world import ToolError

STATUSES = {"open", "waiting_on_customer", "with_person", "solved"}


def _digest(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


def _key(ticket_id, line_id, action):
    """Stable for a single effect, distinct for a genuinely new effect.

    Money actions are keyed only by ticket/line/action (B15).  Replies, notes
    and repeated status transitions are different effects whenever their
    content differs, so the content digest keeps retries idempotent without
    swallowing a later reply or a later status change.
    """
    return "%s:%s:%s" % (ticket_id, line_id, action)


class DeadlineError(TimeoutError):
    pass


def _call(world, name, arguments, deadline=30, clock=None, sleep=None):
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    started = clock()
    last_error = None
    for attempt in range(3):
        if attempt and clock() >= started + deadline:
            raise DeadlineError("help-desk call exceeded its deadline") from last_error
        try:
            result = world.call(name, dict(arguments))
            if isinstance(result, dict) and isinstance(result.get("status"), int) and result.get("error"):
                raise ToolError(result["status"], str(result["error"]), code=str(result["error"]))
            return result
        except ToolError as exc:
            if exc.status != 503:
                raise
            last_error = exc
            if attempt == 2:
                raise
            # Brief backoff; the key and exact arguments stay unchanged.
            sleep(0.01)
    raise last_error


def get_ticket(world, ticket_id, deadline=30, clock=None, sleep=None):
    return _call(world, "helpdesk_get_ticket", {"ticket_id": str(ticket_id)}, deadline, clock, sleep)


def reply(world, ticket_id, line_id, text, deadline=30, clock=None, sleep=None):
    return _call(world, "helpdesk_reply", {
        "text": str(text), "ticket_id": str(ticket_id),
        "idempotency_key": _key(ticket_id, line_id, "reply:" + _digest(text)),
    }, deadline, clock, sleep)


def note(world, ticket_id, line_id, text, deadline=30, clock=None, sleep=None):
    return _call(world, "helpdesk_note", {
        "text": str(text), "ticket_id": str(ticket_id),
        "idempotency_key": _key(ticket_id, line_id, "note:" + _digest(text)),
    }, deadline, clock, sleep)


def set_status(world, ticket_id, line_id, status, deadline=30, clock=None, sleep=None):
    if status not in STATUSES:
        raise ValueError("unsupported help-desk status: %s" % status)
    return _call(world, "helpdesk_set_status", {
        "status": status, "ticket_id": str(ticket_id),
        "idempotency_key": _key(ticket_id, line_id, "status:" + status),
    }, deadline, clock, sleep)


def customer_returns(world, customer, days=90, deadline=30, clock=None, sleep=None):
    return _call(world, "helpdesk_customer_returns", {"days": int(days), "customer": str(customer)},
                 deadline, clock, sleep)
