"""Loopback HTTP adapter for health probes and webhook deliveries."""

import json
import sys
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, HTTPServer

from returns.decide import decide
from returns.extract import extract

from .env import build_app, load_config
from .kinds import route
from .pipeline import App
from .store import Store


class FixtureWorld:
    """In-process test fixture world used only by explicit fixture deliveries."""
    def __init__(self, fixture):
        self.fixture = dict(fixture or {})
        self.calls = []
        self.ticket_id = str(self.fixture.get("ticket_id", "fixture-ticket"))
        self.order_id = str(self.fixture.get("order_id", "o1"))
        self.customer = str(self.fixture.get("customer", "fixture-customer"))
        self.email = str(self.fixture.get("email", "fixture@example.invalid"))

    def call(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "helpdesk_get_ticket":
            body = str(self.fixture.get("reason") or self.fixture.get("text") or "")
            return {"ticket_id": self.ticket_id, "text": body, "merged_into": "", "replies": 0,
                    "ticket": {"id": self.ticket_id, "channel": "email", "customer": self.customer,
                               "email": self.email, "order_id": self.order_id, "status": "open", "text": body}}
        if name == "payments_get_order":
            paid = self.fixture.get("paid_cents", self.fixture.get("paid", 2000))
            if isinstance(paid, str) and "." in paid:
                paid = int((Decimal(paid) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            line = {"line_id": "L1", "sku": "fixture-item", "name": "Fixture item", "qty": 1,
                    "paid": int(paid), "list_price": int(paid), "final_sale": bool(self.fixture.get("final_sale", False)),
                    "parts": [], "refunded": 0, "credited": 0, "remaining": int(paid)}
            lines = {"L1": line}
            shipping = int(self.fixture.get("shipping_cents", 0) or 0)
            if shipping:
                lines["SHIP"] = {"line_id": "SHIP", "name": "Shipping", "sku": "shipping", "paid": shipping,
                                 "list_price": shipping, "final_sale": False, "parts": [], "refunded": 0,
                                 "credited": 0, "remaining": shipping}
            return {"order": {"id": self.order_id, "customer": self.customer, "email": self.email,
                               "gift": bool(self.fixture.get("gift", False)),
                               "delivered_on": self.fixture.get("delivered_on", "2026-12-01"),
                               "dispute_open": bool(self.fixture.get("dispute_open", False)), "lines": lines}}
        if name == "payments_find_orders":
            return {"order_ids": [self.order_id]}
        if name == "helpdesk_customer_returns":
            return {"count": int(self.fixture.get("returns_in_90_days", 0))}
        if name == "teamchat_request_approval":
            return {"approval_id": "fixture-approval"}
        if name == "payments_replacement" and self.fixture.get("out_of_stock"):
            return {"out_of_stock": True}
        return {"ok": True}


def _fixture_facts(payload, virtual_now, policy_version):
    facts = extract(payload.get("reason") or payload.get("text") or "")
    facts.update({
        "identified": bool(payload.get("identified", True)),
        "price_paid": payload.get("price_paid", "20.00"),
        "delivered_on": payload.get("delivered_on", "2026-12-01"),
        "virtual_now": virtual_now,
        "final_sale": bool(payload.get("final_sale", False)),
        "gift_recipient": bool(payload.get("gift", False)),
        "returns_in_90_days": int(payload.get("returns_in_90_days", 0)),
        "open_dispute": bool(payload.get("dispute_open", False)),
    })
    return decide(facts, policy_version=policy_version)


def _health(payload, policy_version):
    virtual_now = payload.get("virtual_now", "2026-12-14")
    decision = _fixture_facts(payload, virtual_now, policy_version)
    return {"pass": True, "action": decision.kind, "mutating": [],
            "policy_version": policy_version, "clauses": list(decision.clauses)}


def make_handler(app, token):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"ok": True, "pass": True, "policy_version": app.policy_version,
                                 "payment_mode": "TEST"})
                return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._send(400, {"error": "invalid JSON"})
                return
            if self.path == "/health":
                self._send(200, _health(payload, app.policy_version))
                return
            if self.path != "/deliver":
                self._send(404, {"error": "not found"})
                return
            if self.headers.get("Authorization") != "Bearer " + token:
                self._send(401, {"error": "unauthorized"})
                return
            working_app = app
            if payload.get("payload", {}).get("fixture"):
                fixture = payload["payload"]
                fixture.setdefault("ticket_id", "fixture-" + str(fixture.get("fixture")))
                fixture.setdefault("order_id", "o1")
                working_app = App(FixtureWorld(fixture), store=Store(), policy_version=app.policy_version)
            try:
                result = route(working_app, payload)
            except Exception as exc:
                self._send(500, {"error": "delivery failed", "detail": str(exc)})
                return
            self._send(200, result)

        def _send(self, status, value):
            body = json.dumps(value, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    return Handler


def serve(app, bind=None, port=None):
    config = getattr(app, "config", {})
    bind = bind or config.get("bind", "127.0.0.1")
    port = config.get("port", 8080) if port is None else port
    server = HTTPServer((bind, int(port)), make_handler(app, config.get("app_token", "")))
    actual_bind, actual_port = server.server_address[:2]
    print("BIND=%s" % actual_bind, flush=True)
    print("PORT=%s" % actual_port, flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main():
    try:
        config = load_config()
        app = build_app()
    except Exception as exc:
        print("counter: %s" % exc, file=sys.stderr)
        return 2
    serve(app, config["bind"], config["port"])
    return 0
