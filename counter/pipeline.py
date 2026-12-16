"""Ticket orchestration: extraction, enrichment, policy, and safe effects."""

import hashlib
from decimal import Decimal

from returns.decide import decide as decide_returns
from returns.decision import Decision
from returns.extract import EXTRACTOR_VERSION, extract
from returns.money import money
from returns.render import SIGNATURE, render
from returns.versions import bind

from . import helpdesk, payments, teamchat
from .cents import from_cents
from .store import Store
from .world import ToolError


class App:
    def __init__(self, world, store=None, policy_version="1", kinds=None):
        self.world = world
        self.store = store or Store()
        self.policy_version = str(policy_version)
        self.decider = decide_returns
        self.kinds = dict(kinds or {})
        self.schedule_hits = []
        self.virtual_now = "2026-12-14"

    def handle_ticket(self, envelope):
        payload = dict(envelope.get("payload") or {})
        ticket_id = str(payload.get("ticket_id") or payload.get("id") or "")
        if not ticket_id:
            return {"status": "rejected", "summary": "missing ticket id"}
        try:
            loaded = helpdesk.get_ticket(self.world, ticket_id)
        except Exception as exc:
            return {"status": "rejected", "summary": "ticket unavailable", "error": str(exc)}
        if not isinstance(loaded, dict) or _is_error(loaded):
            return {"status": "rejected", "summary": "ticket unavailable"}
        ticket = loaded.get("ticket") if isinstance(loaded.get("ticket"), dict) else {}
        merged = loaded.get("merged_into") or ticket.get("merged_into")
        if merged:
            result = {"status": "handled", "summary": "merged ticket", "reply": ""}
            self.store.remember_ticket(ticket_id, self.policy_version)
            self.store.mark_processed(ticket_id, "merged:%s" % merged, result)
            return result

        latest = loaded.get("text") or ticket.get("text") or ""
        order_id = payload.get("order_id") or ticket.get("order_id") or ""
        customer_id = ticket.get("customer") or ""
        email = ticket.get("email") or ""
        extracted = extract(latest)
        if not email:
            email = extracted.get("email") or ""
        if not order_id and extracted.get("order_number"):
            order_id = extracted["order_number"]
        fingerprint = hashlib.sha256((str(latest) + "\0" + str(order_id)).encode("utf-8")).hexdigest()
        bound = self.store.remember_ticket(ticket_id, self.policy_version)
        version = bound["policy_version"]
        previous = self.store.processed(ticket_id, fingerprint)
        if previous is not None:
            prior_reply = previous.get("reply", "") if previous.get("summary") == "credit_offer" else ""
            return {"status": previous.get("status", "handled"),
                    "summary": "already processed", "reply": prior_reply}
        self.store.set_ticket_data(ticket_id, customer=customer_id, email=email,
                                   order_id=order_id, extractor_version=EXTRACTOR_VERSION,
                                   source_message=latest)

        # R11 message-level safety/legal signals are handled before order lookup.
        if extracted.get("injury_or_safety") or extracted.get("legal_threat"):
            facts = dict(extracted)
            facts.update({"identified": True, "injury_or_safety": extracted.get("injury_or_safety"),
                          "legal_threat": extracted.get("legal_threat"), "virtual_now": self.virtual_now,
                          "delivered_on": self.virtual_now})
            decision = self.decider(facts, version)
            result = self._act(ticket_id, "ticket", decision, {}, version)
            self.store.mark_processed(ticket_id, fingerprint, result)
            return result

        if not order_id and (email or customer_id):
            try:
                found = self.world.call("payments_find_orders", {"query": email or customer_id})
            except Exception:
                found = {}
            if isinstance(found, list):
                candidates = found
            elif isinstance(found, dict):
                candidates = (found.get("order_ids") or found.get("orders")
                              or found.get("ids") or [])
            else:
                candidates = []
            if len(candidates) == 1:
                candidate = candidates[0]
                order_id = (candidate.get("id") or candidate.get("order_id")
                            if isinstance(candidate, dict) else candidate)

        if not order_id:
            facts = dict(extracted)
            facts.update({"identified": False, "virtual_now": self.virtual_now})
            decision = self.decider(facts, version)
            context = {"ticket_id": ticket_id, "order_id": "", "customer": customer_id,
                       "reason": "R9 identification request"}
            result = self._act(ticket_id, "ticket", decision, context, version)
            self.store.mark_processed(ticket_id, fingerprint, result)
            return result

        try:
            order_result = self.world.call("payments_get_order", {"order_id": str(order_id)})
        except Exception as exc:
            return {"status": "rejected", "summary": "order unavailable", "error": str(exc)}
        if not isinstance(order_result, dict) or _is_error(order_result):
            return {"status": "rejected", "summary": "order unavailable"}
        order_data = order_result.get("order") if isinstance(order_result.get("order"), dict) else order_result
        mapped = map_order(order_data)
        customer_id = mapped.get("customer") or customer_id
        if not customer_id:
            customer_id = "unknown-customer"
        try:
            history = helpdesk.customer_returns(self.world, customer_id, 90)
            return_count = _return_count(history)
        except Exception:
            return_count = 0

        line = _select_line(mapped.get("lines", []), latest, extracted)
        if line is None:
            facts = dict(extracted)
            facts.update({"identified": False, "virtual_now": self.virtual_now})
            decision = self.decider(facts, version)
            context = {"ticket_id": ticket_id, "order_id": str(order_id), "customer": customer_id,
                       "reason": "R9 line identification request"}
            result = self._act(ticket_id, "ticket", decision, context, version)
            self.store.mark_processed(ticket_id, fingerprint, result)
            return result

        facts = dict(extracted)
        if facts.get("worn_or_unused") is None:
            # The fixed extraction default treats an unreported condition as the
            # ordinary return state; explicit wear/use is never overridden.
            facts["unused"] = True
            facts["original_condition"] = True
        facts.update({
            "identified": True,
            "price_paid": line["paid"],
            "remaining": line["remaining"],
            "refunded": line.get("refunded", "0.00"),
            "delivered_on": mapped.get("delivered_on"),
            "virtual_now": self.virtual_now,
            "final_sale": line.get("final_sale", False),
            "gift_recipient": bool(extracted.get("gift_recipient_speaking") or mapped.get("gift")),
            "open_dispute": mapped.get("open_dispute", False),
            "returns_in_90_days": return_count,
            "line_id": line["line_id"],
            "list_price": line["list_price"],
            "incomplete": bool(extracted.get("incomplete") or extracted.get("missing_parts")),
        })
        if facts.get("wrong_item") or facts.get("damaged_on_arrival") or facts.get("defective") or facts.get("refused_delivery"):
            # R5 refunds the original shipping fee only up to what is still
            # unrefunded.  It is a separate SHIP line, never part of the item line.
            shipping = min(money(mapped.get("shipping", "0.00")),
                           money(mapped.get("shipping_remaining", "0.00")))
            facts["shipping"] = format(shipping, ".2f")
            facts["remaining"] = money(money(line["remaining"]) + money(mapped.get("shipping_remaining", "0.00")))
            shipping_amount = format(shipping, ".2f")
        else:
            shipping_amount = "0.00"
        facts["shipping_amount"] = shipping_amount
        if line.get("parts") and extracted.get("kit_part"):
            parts = []
            total_list = sum((money(part["list_price"]) for part in line["parts"]), Decimal("0.00"))
            for part in line["parts"]:
                part_name = (part.get("name", "") + " " + part.get("part_id", "")).lower()
                if part_name.strip():
                    match = extracted["kit_part"].lower() in part_name
                else:
                    match = bool(part.get("returned"))
                parts.append({"list_price": part["list_price"], "returned": bool(match)})
            facts["kit"] = {"kit_price": line["paid"], "parts": parts,
                            "sum_list": format(total_list, ".2f")}
        elif line.get("kit"):
            facts["kit"] = line["kit"]
        context = {
            "order_id": mapped.get("order_id") or str(order_id),
            "customer": customer_id,
            "shipping_line_id": "SHIP" if money(facts["shipping_amount"]) > 0 else "",
            "shipping_amount": facts["shipping_amount"],
            "reason": ", ".join(sorted(set(_decision_clauses(facts)))) or "Returns policy",
        }
        self.store.set_ticket_data(ticket_id, order_id=context["order_id"], customer=customer_id,
                                   facts=facts, line_id=line["line_id"])
        app = self
        decision = app.decider(facts, version)
        result = self._act(ticket_id, line["line_id"], decision, context, version, line=line)
        self.store.mark_processed(ticket_id, fingerprint, result)
        return result

    def _act(self, ticket_id, line_id, decision, context, version, line=None):
        context = dict(context or {})
        action = decision.kind
        if action == "hand_to_person":
            reply_body = "(R11): A person will take a look and help you with this.\n" + SIGNATURE
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "with_person")
            except Exception:
                pass
            return {"status": "handled", "summary": "hand_to_person", "reply": reply_body,
                    "decision": decision.to_dict()}
        if action == "ask_identifier":
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "waiting_on_customer")
            except Exception:
                return {"status": "rejected", "summary": "reply unavailable", "reply": ""}
            return {"status": "handled", "summary": "ask_identifier", "reply": reply_body,
                    "decision": decision.to_dict()}
        if action in ("decline", "no_return"):
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "solved")
            except Exception:
                pass
            return {"status": "handled", "summary": "decline" if action == "decline" else "no_return",
                    "reply": reply_body, "decision": decision.to_dict()}
        if action == "credit_offer":
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "waiting_on_customer")
            except Exception:
                pass
            return {"status": "handled", "summary": "credit_offer", "reply": reply_body,
                    "decision": decision.to_dict()}
        if action == "replacement":
            context.setdefault("order_id", "")
            try:
                outcome = payments.replacement(self.store, self.world, ticket_id, line_id, context)
            except Exception as exc:
                return {"status": "rejected", "summary": "replacement unavailable", "error": str(exc)}
            if _is_refused(outcome) and _error_name(outcome) == "out_of_stock":
                fallback = decision.fallback_amount
                kind = "credit" if "R8" in decision.clauses else "refund"
                fallback_decision = Decision(kind, list(decision.clauses), amount=fallback,
                                             needs_approval=money(fallback) > money(bind(version)["approval_limit"]),
                                             policy_version=version, free_label=True)
                if fallback_decision.needs_approval and "R10" not in fallback_decision.clauses:
                    fallback_decision.clauses += ("R10",)
                return self._act(ticket_id, line_id, fallback_decision, context, version, line=line)
            if _is_refused(outcome):
                return {"status": "rejected", "summary": "replacement refused", "reply": ""}
            if decision.free_label:
                try:
                    payments.label(self.store, self.world, ticket_id, line_id, context, free=True)
                except Exception:
                    pass
            self.store.set_pending_amount(ticket_id, line_id, decision.fallback_amount)
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "solved")
            except Exception:
                pass
            return {"status": "handled", "summary": "replacement", "reply": reply_body,
                    "decision": decision.to_dict()}
        if action == "exchange":
            context.setdefault("order_id", "")
            sku = line.get("sku", "") if line else ""
            if not sku:
                return {"status": "rejected", "summary": "exchange needs a person"}
            try:
                outcome = payments.exchange(self.store, self.world, ticket_id, line_id, sku, context)
            except Exception:
                outcome = {"refused": True}
            if _is_refused(outcome):
                return {"status": "rejected", "summary": "exchange refused"}
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "solved")
            except Exception:
                pass
            return {"status": "handled", "summary": "exchange", "reply": reply_body,
                    "decision": decision.to_dict()}
        if action in ("refund", "credit"):
            if decision.amount is None or decision.amount <= 0:
                return {"status": "rejected", "summary": "invalid money amount"}
            if decision.needs_approval:
                context["action"] = action
                context["clauses"] = list(decision.clauses)
                reason = "%s - returns policy movement" % ", ".join(decision.clauses)
                approval = teamchat.request_approval(self.store, self.world, ticket_id, line_id,
                                                     decision.amount, reason, version, context)
                if not isinstance(approval, dict) or not approval.get("approval_id"):
                    return {"status": "rejected", "summary": "approval unavailable"}
                try:
                    helpdesk.note(self.world, ticket_id, line_id,
                                  "R10 approval requested for %s under policy %s." %
                                  (format(decision.amount, ".2f"), version))
                except Exception:
                    pass
                return {"status": "deferred", "summary": "approval pending",
                        "approval_id": approval["approval_id"], "decision": decision.to_dict()}
            context.setdefault("reason", ", ".join(decision.clauses) or "Returns policy")
            try:
                outcome = self._pay(ticket_id, line_id, action, decision.amount, context)
            except Exception as exc:
                return {"status": "rejected", "summary": "payment unavailable", "error": str(exc)}
            if _is_refused(outcome):
                return {"status": "rejected", "summary": "payment refused", "decision": decision.to_dict()}
            reply_body = render(decision)
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "solved")
            except Exception:
                pass
            return {"status": "handled", "summary": action, "reply": reply_body,
                    "decision": decision.to_dict()}
        return {"status": "rejected", "summary": "unsupported decision"}

    def _pay(self, ticket_id, line_id, action, amount, context):
        """Execute one policy movement, splitting R5 shipping onto the SHIP line."""
        total = money(amount)
        shipping = money(context.get("shipping_amount", "0.00"))
        shipping_line = str(context.get("shipping_line_id") or "")
        if not shipping_line:
            shipping = money("0.00")
        shipping = min(shipping, total)
        item_amount = money(total - shipping)
        outcome = {"ok": True}
        if item_amount > 0:
            if action == "credit":
                outcome = payments.credit(self.store, self.world, ticket_id, line_id, item_amount, context)
            else:
                outcome = payments.refund(self.store, self.world, ticket_id, line_id, item_amount, context)
            if _is_refused(outcome):
                return outcome
        if shipping > 0:
            shipping_context = dict(context)
            shipping_context["reason"] = "R5 shipping refund (SHIP line)"
            if action == "credit":
                outcome = payments.credit(self.store, self.world, ticket_id, shipping_line,
                                          shipping, shipping_context)
            else:
                outcome = payments.refund(self.store, self.world, ticket_id, shipping_line,
                                          shipping, shipping_context)
        return outcome

    def handle_approval(self, payload):
        payload = dict(payload or {})
        approval_id = payload.get("approval_id")
        link = self.store.approval_by_id(approval_id) if approval_id else None
        if not link:
            return {"status": "rejected", "summary": "unknown approval"}
        if (link.get("status") in ("completed", "rejected")
                or (link.get("status") == "unknown" and payload.get("decision") not in ("approved", "rejected"))):
            return {"status": "handled", "summary": "approval already processed"}
        event_id = payload.get("event_id")
        if event_id:
            self.store.update_approval(approval_id, event_id=event_id)
        decision_value = payload.get("decision")
        ticket_id = link["ticket_id"]
        line_id = link["line_id"]
        clauses = list((link.get("context") or {}).get("clauses") or ["R1", "R5", "R10"])
        if decision_value != "approved":
            status_value = "rejected" if decision_value == "rejected" else "unknown"
            self.store.update_approval(approval_id, status=status_value, event_id=event_id)
            if decision_value != "rejected":
                # Pending/unknown is not a decision: wait, and do not tell the
                # customer that a payment was refused.
                try:
                    helpdesk.set_status(self.world, ticket_id, line_id, "with_person")
                except Exception:
                    pass
                return {"status": "deferred", "summary": "approval still pending"}
            reply_body = "R10: This payment was not approved, so no refund or credit was issued.\n" + SIGNATURE
            try:
                helpdesk.reply(self.world, ticket_id, line_id, reply_body)
                helpdesk.set_status(self.world, ticket_id, line_id, "with_person")
            except Exception:
                pass
            return {"status": "handled", "summary": "approval not approved", "reply": reply_body}

        context = dict(link.get("context") or {})
        context.setdefault("order_id", "")
        context.setdefault("customer", "unknown-customer")
        action = context.get("action", link.get("action", "refund"))
        amount = money(link["amount"])
        if amount <= 0:
            self.store.update_approval(approval_id, status="completed", outcome="R6 no remaining amount")
            return {"status": "rejected", "summary": "no remaining amount"}
        context["reason"] = ", ".join(clauses)
        try:
            outcome = self._pay(ticket_id, line_id, action, amount, context)
        except Exception as exc:
            return {"status": "rejected", "summary": "approved payment unavailable", "error": str(exc)}
        if _is_refused(outcome):
            return {"status": "rejected", "summary": "approved payment refused"}
        self.store.update_approval(approval_id, status="completed", event_id=event_id,
                                   paid_amount=format(amount, ".2f"))
        decision = Decision(action, clauses, amount=amount, policy_version=link.get("policy_version", "1"))
        reply_body = render(decision)
        try:
            helpdesk.reply(self.world, ticket_id, line_id, reply_body)
            helpdesk.set_status(self.world, ticket_id, line_id, "solved")
        except Exception:
            pass
        return {"status": "handled", "summary": action, "reply": reply_body,
                "decision": decision.to_dict()}

    def handle_refund_settled(self, payload):
        payload = dict(payload or {})
        event_id = payload.get("event_id") or payload.get("refund_id") or "settled"
        self.store.add_event("refund.settled:%s" % event_id, payload)
        return {"status": "handled", "summary": "refund settlement recorded"}


def handle_schedule(app, envelope):
    kind = str(envelope.get("kind", "schedule.packing_report"))
    app.schedule_hits.append(kind)
    return {"status": "handled", "summary": "packing report recorded"}


def map_order(raw):
    """Normalize both the world response and legacy list-shaped examples."""
    raw = raw or {}
    if isinstance(raw.get("order"), dict):
        raw = raw["order"]
    source_lines = raw.get("lines") or []
    if isinstance(source_lines, dict):
        entries = list(source_lines.items())
    else:
        entries = [(item.get("line_id", "L%s" % (index + 1)), item)
                   for index, item in enumerate(source_lines)]
    items = []
    shipping = Decimal("0.00")
    shipping_remaining = Decimal("0.00")
    for key, source in entries:
        if not isinstance(source, dict):
            continue
        line_id = str(source.get("line_id") or key)
        paid = _world_money(source.get("paid", 0))
        remaining = _world_money(source.get("remaining", source.get("paid", 0)))
        line_name = str(source.get("name", ""))
        if line_id == "SHIP" or line_name.lower() == "shipping" or str(source.get("sku", "")).lower() == "shipping":
            shipping = paid
            shipping_remaining = remaining
            continue
        parts = []
        raw_parts = source.get("parts") or source.get("kit_parts") or []
        for part in raw_parts:
            parts.append({
                "part_id": str(part.get("part_id") or part.get("part") or part.get("name") or ""),
                "name": str(part.get("name") or part.get("part") or part.get("part_id") or ""),
                "list_price": format(_world_money(part.get("list_price", 0)), ".2f"),
                "returned": part.get("returned"),
            })
        line = {
            "line_id": line_id,
            "sku": str(source.get("sku", "")),
            "name": line_name,
            "paid": format(paid, ".2f"),
            "list_price": format(_world_money(source.get("list_price", source.get("paid", 0))), ".2f"),
            "final_sale": bool(source.get("final_sale", False)),
            "parts": parts,
            "kit_parts": parts,
            "refunded": format(_world_money(source.get("refunded", 0)), ".2f"),
            "credited": format(_world_money(source.get("credited", 0)), ".2f"),
            "remaining": format(remaining, ".2f"),
        }
        if parts:
            line["kit"] = {"kit_price": line["paid"], "parts": parts}
        items.append(line)
    if not items and isinstance(source_lines, list):
        items = []
    shipping_raw = raw.get("shipping")
    if shipping_raw is not None and not shipping:
        shipping = _world_money(shipping_raw, legacy=True)
        shipping_remaining = shipping
    return {
        "order_id": str(raw.get("id") or raw.get("order_id") or ""),
        "customer": str(raw.get("customer") or ""),
        "customer_email": str(raw.get("email") or raw.get("customer_email") or ""),
        "email": str(raw.get("email") or raw.get("customer_email") or ""),
        "gift": bool(raw.get("gift", False)),
        "delivered_on": raw.get("delivered_on"),
        "shipping": format(shipping, ".2f"),
        "shipping_remaining": format(shipping_remaining, ".2f"),
        "open_dispute": bool(raw.get("dispute_open", raw.get("open_dispute", False))),
        "dispute_open": bool(raw.get("dispute_open", raw.get("open_dispute", False))),
        "lines": items,
    }


def _world_money(value, legacy=False):
    if value is None:
        return Decimal("0.00")
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("world money must be integer cents or decimal strings")
    if isinstance(value, int):
        return from_cents(value)
    if legacy and isinstance(value, str) and value.isdigit():
        return from_cents(int(value))
    return money(value)


def _select_line(lines, latest, extracted):
    if not lines:
        return None
    if extracted.get("line_reference"):
        ref = extracted["line_reference"].lower()
        for line in lines:
            if ref in (line["line_id"].lower(), line["sku"].lower()):
                return line
    lower = str(latest).lower()
    part = extracted.get("kit_part")
    if part:
        for line in lines:
            if any(part.lower() in (p.get("name", "") + " " + p.get("part_id", "")).lower()
                   for p in line.get("parts", [])):
                return line
    for line in lines:
        name = line.get("name", "").lower()
        sku = line.get("sku", "").lower()
        if name and name in lower or sku and sku in lower:
            return line
    return lines[0] if len(lines) == 1 else lines[0]


def _world_error(result):
    if isinstance(result, dict) and isinstance(result.get("status"), int) and result.get("error"):
        raise ToolError(result["status"], str(result["error"]), code=str(result["error"]))


def _is_error(value):
    return isinstance(value, dict) and isinstance(value.get("status"), int) and bool(value.get("error"))


def _error_name(value):
    if isinstance(value, dict):
        if value.get("out_of_stock"):
            return "out_of_stock"
        return str(value.get("error", ""))
    return ""


def _is_refused(value):
    return isinstance(value, dict) and (bool(value.get("refused")) or bool(value.get("error"))
                                        or bool(value.get("out_of_stock")))


def _return_count(history):
    """Read the world's count or list shape without trusting the ticket text."""
    if isinstance(history, list):
        return len(history)
    if not isinstance(history, dict):
        return 0
    count = history.get("count")
    if isinstance(count, int) and not isinstance(count, bool):
        return count
    entries = history.get("returns")
    if isinstance(entries, list):
        return len(entries)
    if isinstance(entries, dict):
        return len(entries)
    if isinstance(entries, int) and not isinstance(entries, bool):
        return entries
    return _integer_value(count)


def _integer_value(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _decision_clauses(facts):
    result = []
    for key, clause in (("wrong_item", "R5"), ("defective", "R3"), ("incomplete", "R7"), ("kit", "R12")):
        if facts.get(key):
            result.append(clause)
    return result
