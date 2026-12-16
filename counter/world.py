"""MCP client for the test world, with strict operation and origin boundaries."""

import json
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class WorldError(Exception):
    pass


class ToolError(WorldError):
    def __init__(self, status, message="tool call failed", code=None):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.error = code or message


OPERATIONS = {
    "helpdesk_get_ticket": {"ticket_id"},
    "helpdesk_reply": {"text", "ticket_id", "idempotency_key"},
    "helpdesk_note": {"text", "ticket_id", "idempotency_key"},
    "helpdesk_set_status": {"status", "ticket_id", "idempotency_key"},
    "helpdesk_customer_returns": {"days", "customer"},
    "payments_get_order": {"order_id"},
    "payments_find_orders": {"query"},
    "payments_refund": {"amount", "reason", "line_id", "order_id", "idempotency_key"},
    "payments_credit": {"amount", "reason", "line_id", "customer", "order_id", "idempotency_key"},
    "payments_exchange": {"sku", "line_id", "order_id", "idempotency_key"},
    "payments_replacement": {"line_id", "order_id", "idempotency_key"},
    "payments_label": {"free", "line_id", "order_id", "idempotency_key"},
    "teamchat_post": {"text", "channel", "idempotency_key"},
    "teamchat_get_approval": {"approval_id"},
    "teamchat_request_approval": {"amount", "reason", "channel", "subject", "idempotency_key"},
    "policy_list": set(),
    "policy_read": {"page_id"},
}

_SESSION_CACHE = {}
_SESSION_LOCK = threading.Lock()


def _origin(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise WorldError("world URL must be HTTP(S)")
    return parsed.scheme.lower(), parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def _validate_call(name, arguments):
    if name not in OPERATIONS:
        raise WorldError("unknown world operation: %s" % name)
    if not isinstance(arguments, dict):
        raise WorldError("tool arguments must be an object")
    required = OPERATIONS[name]
    missing = required - set(arguments)
    extra = set(arguments) - required
    if missing or extra:
        raise WorldError("invalid %s arguments (missing=%s extra=%s)" %
                         (name, sorted(missing), sorted(extra)))


class WorldClient:
    def __init__(self, mcp_url, token, transport=None):
        if not mcp_url:
            raise WorldError("WORLD_MCP_URL is required")
        self.mcp_url = mcp_url
        self.token = token or ""
        self.transport = transport or mcp_transport
        self._origin = _origin(mcp_url)

    def call(self, name, arguments):
        return self.call_at(self.mcp_url, name, arguments)

    def call_at(self, url, name, arguments):
        if _origin(url) != self._origin:
            raise WorldError("refusing a call outside the configured world origin")
        _validate_call(name, arguments)
        result = self.transport(url, self.token, name, dict(arguments))
        if (isinstance(result, dict) and not result.get("refused")
                and isinstance(result.get("status"), int) and result.get("error")
                and result["status"] >= 400):
            raise ToolError(result["status"], str(result["error"]), code=str(result["error"]))
        return result


def mcp_transport(url, token, name, arguments):
    """Initialize and call a streamable-HTTP MCP endpoint; cache its session."""
    key = (url, token)
    with _SESSION_LOCK:
        session = _SESSION_CACHE.get(key)
    if session is None:
        init = _post(url, token, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-06-18",
                                             "capabilities": {},
                                             "clientInfo": {"name": "halden-returns", "version": "1"}}})
        session = init.get("session")
        _post(url, token, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, session=session,
              allow_empty=True)
        with _SESSION_LOCK:
            _SESSION_CACHE[key] = session
    response = _post(url, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": name, "arguments": arguments}}, session=session)
    result = response.get("result", response)
    if isinstance(result, dict) and result.get("isError"):
        content = result.get("content") or []
        value = _content_value(content)
        if isinstance(value, dict):
            value.setdefault("refused", True)
            if "error" not in value:
                value["error"] = value.get("code") or "tool_refused"
            return value
        return {"refused": True, "error": "tool_refused", "message": str(value)}
    if isinstance(result, dict) and "content" in result:
        value = _content_value(result["content"])
        return value
    return result


def _content_value(content):
    for block in content:
        if block.get("type") == "text":
            text = block.get("text", "")
            try:
                return json.loads(text)
            except (TypeError, ValueError):
                return text
    return content


def _post(url, token, message, session=None, allow_empty=False):
    data = json.dumps(message, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if session:
        headers["Mcp-Session-Id"] = session
    request = Request(url, data=data, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=10) as response:
            status = response.getcode()
            raw = response.read()
            session_id = response.headers.get("Mcp-Session-Id")
    except HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            body = str(exc)
        raise ToolError(exc.code, body or str(exc), code=_error_code(body)) from exc
    except URLError as exc:
        raise WorldError(str(exc)) from exc
    if status >= 400:
        raise ToolError(status, raw.decode("utf-8", "replace"))
    if not raw and allow_empty:
        return {"session": session_id}
    text = raw.decode("utf-8", "replace")
    parsed = None
    try:
        parsed = json.loads(text)
    except ValueError:
        for line in text.splitlines():
            if line.startswith("data:"):
                try:
                    parsed = json.loads(line[5:].strip())
                    break
                except ValueError:
                    continue
    if parsed is None:
        if allow_empty:
            return {"session": session_id}
        raise WorldError("MCP endpoint returned an unreadable response")
    if isinstance(parsed, dict) and "error" in parsed and "result" not in parsed:
        error = parsed["error"]
        raise ToolError(status, str(error), code=_error_code(error))
    if isinstance(parsed, dict):
        parsed["session"] = session_id
    return parsed


def _error_code(body):
    try:
        value = json.loads(body) if isinstance(body, str) else body
        if isinstance(value, dict):
            return value.get("error") or value.get("code")
    except ValueError:
        pass
    return None
