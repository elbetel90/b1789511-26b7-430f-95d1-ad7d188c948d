"""Exact event routing; unknown event names never fall through to a ticket."""


def route(app, envelope):
    envelope = dict(envelope or {})
    kind = envelope.get("kind", "")
    if envelope.get("virtual_now"):
        app.virtual_now = str(envelope["virtual_now"])
    if kind in getattr(app, "kinds", {}):
        return app.kinds[kind](app, envelope)
    if kind == "schedule.packing_report":
        from .pipeline import handle_schedule
        return handle_schedule(app, envelope)
    if kind in ("ticket.created", "ticket.updated"):
        return app.handle_ticket(envelope)
    if kind == "approval.decided":
        return app.handle_approval(envelope.get("payload") or {})
    if kind == "webhook":
        payload = envelope.get("payload") or {}
        event_type = payload.get("type")
        data = payload.get("data") or {}
        if event_type == "approval.decided":
            return app.handle_approval(data)
        if event_type == "refund.settled":
            return app.handle_refund_settled(data)
        return {"status": "rejected", "summary": "unknown webhook"}
    return {"status": "rejected", "summary": "unknown kind"}


def handle_schedule(app, envelope):
    del envelope
    kind = "schedule.packing_report"
    app.schedule_hits.append(kind)
    return {"status": "handled", "summary": "packing report recorded"}
