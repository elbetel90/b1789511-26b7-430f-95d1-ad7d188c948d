"""Small durable SQLite ledger for ticket bindings, effects, and approvals."""

import json
import os
import sqlite3
import threading
from decimal import Decimal


def _dump(value):
    return json.dumps(value, default=lambda item: format(item, "f") if isinstance(item, Decimal) else str(item),
                      separators=(",", ":"), sort_keys=True)


def _load(value, default=None):
    return json.loads(value) if value else default


class Store:
    def __init__(self, path=":memory:"):
        if path != ":memory:":
            folder = os.path.dirname(os.path.abspath(path))
            os.makedirs(folder, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._approval_objects = {}
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    policy_version TEXT NOT NULL,
                    data TEXT NOT NULL DEFAULT '{}',
                    fingerprint TEXT,
                    last_result TEXT
                );
                CREATE TABLE IF NOT EXISTS effects (
                    effect_key TEXT PRIMARY KEY,
                    amount INTEGER,
                    action TEXT NOT NULL,
                    result TEXT
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending (
                    ticket_id TEXT NOT NULL,
                    line_id TEXT NOT NULL,
                    amount TEXT,
                    PRIMARY KEY(ticket_id, line_id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    event_key TEXT PRIMARY KEY,
                    data TEXT NOT NULL
                );
            """)

    @property
    def effects(self):
        with self._lock:
            return [dict(row) for row in self._db.execute("SELECT * FROM effects ORDER BY rowid")]

    @property
    def tickets(self):
        with self._lock:
            result = {}
            for row in self._db.execute("SELECT * FROM tickets"):
                item = _load(row["data"], {})
                item.update({"ticket_id": row["ticket_id"], "policy_version": row["policy_version"]})
                if row["fingerprint"] is not None:
                    item["fingerprint"] = row["fingerprint"]
                result[row["ticket_id"]] = item
            return result

    @property
    def approvals(self):
        with self._lock:
            return {row["approval_id"]: _load(row["data"], {})
                    for row in self._db.execute("SELECT * FROM approvals")}

    def remember_ticket(self, ticket_id, policy_version="1"):
        ticket_id = str(ticket_id)
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO tickets(ticket_id, policy_version, data) VALUES(?,?,?)",
                             (ticket_id, str(policy_version), "{}"))
            row = self._db.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
        value = _load(row["data"], {})
        value.update({"ticket_id": ticket_id, "policy_version": row["policy_version"]})
        if row["fingerprint"] is not None:
            value["fingerprint"] = row["fingerprint"]
        return value

    def set_ticket_data(self, ticket_id, **updates):
        ticket_id = str(ticket_id)
        self.remember_ticket(ticket_id)
        with self._lock, self._db:
            row = self._db.execute("SELECT data FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
            data = _load(row["data"], {})
            data.update(updates)
            self._db.execute("UPDATE tickets SET data=? WHERE ticket_id=?", (_dump(data), ticket_id))
        return data

    def mark_processed(self, ticket_id, fingerprint, result):
        self.remember_ticket(ticket_id)
        with self._lock, self._db:
            self._db.execute("UPDATE tickets SET fingerprint=?, last_result=? WHERE ticket_id=?",
                             (str(fingerprint), _dump(result), str(ticket_id)))

    def processed(self, ticket_id, fingerprint):
        with self._lock:
            row = self._db.execute("SELECT fingerprint,last_result FROM tickets WHERE ticket_id=?",
                                   (str(ticket_id),)).fetchone()
        if not row or row["fingerprint"] != str(fingerprint):
            return None
        return _load(row["last_result"], None)

    def effect(self, effect_key):
        with self._lock:
            row = self._db.execute("SELECT * FROM effects WHERE effect_key=?", (str(effect_key),)).fetchone()
            return dict(row) if row else None

    def has_effect(self, effect_key):
        return self.effect(effect_key) is not None

    def add_effect(self, effect_key, amount, action, result):
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO effects(effect_key,amount,action,result) VALUES(?,?,?,?)",
                             (str(effect_key), amount, str(action), _dump(result)))
        return self.effect(effect_key)

    def update_effect_result(self, effect_key, result):
        with self._lock, self._db:
            self._db.execute("UPDATE effects SET result=? WHERE effect_key=?", (_dump(result), str(effect_key)))

    def set_pending_amount(self, ticket_id, line_id, amount):
        with self._lock, self._db:
            if amount is None:
                self._db.execute("DELETE FROM pending WHERE ticket_id=? AND line_id=?", (str(ticket_id), str(line_id)))
            else:
                self._db.execute("INSERT OR REPLACE INTO pending(ticket_id,line_id,amount) VALUES(?,?,?)",
                                 (str(ticket_id), str(line_id), str(amount)))

    def pending_amount(self, ticket_id, line_id):
        with self._lock:
            row = self._db.execute("SELECT amount FROM pending WHERE ticket_id=? AND line_id=?",
                                   (str(ticket_id), str(line_id))).fetchone()
        return row["amount"] if row else None

    def save_approval(self, approval_id, data, idempotency_key=None):
        if not approval_id:
            return None
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO approvals(approval_id,idempotency_key,data) VALUES(?,?,?)",
                             (str(approval_id), idempotency_key, _dump(data)))
        return self.approval_by_id(approval_id)

    def save_approval_key(self, idempotency_key, approval_id, data):
        """Save a correlation; repeated key returns the original approval record."""
        with self._lock:
            row = self._db.execute("SELECT data FROM approvals WHERE idempotency_key=?",
                                   (str(idempotency_key),)).fetchone()
            if row:
                return _load(row["data"], {})
        return self.save_approval(approval_id, data, idempotency_key)

    def approval_by_id(self, approval_id):
        key = str(approval_id)
        with self._lock:
            if key in self._approval_objects:
                return self._approval_objects[key]
            row = self._db.execute("SELECT data FROM approvals WHERE approval_id=?", (key,)).fetchone()
            if not row:
                return None
            value = _load(row["data"], None)
            self._approval_objects[key] = value
            return value

    def approval_by_key(self, key):
        with self._lock:
            row = self._db.execute("SELECT data FROM approvals WHERE idempotency_key=?", (str(key),)).fetchone()
        return _load(row["data"], None) if row else None

    def update_approval(self, approval_id, **updates):
        current = self.approval_by_id(approval_id)
        if current is None:
            return None
        current.update(updates)
        with self._lock, self._db:
            self._db.execute("UPDATE approvals SET data=? WHERE approval_id=?", (_dump(current), str(approval_id)))
        return current

    def event(self, event_key):
        with self._lock:
            row = self._db.execute("SELECT data FROM events WHERE event_key=?", (str(event_key),)).fetchone()
        return _load(row["data"], None) if row else None

    def add_event(self, event_key, data):
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO events(event_key,data) VALUES(?,?)", (str(event_key), _dump(data)))
        return self.event(event_key)
