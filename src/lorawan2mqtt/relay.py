"""Command relay of the USB bridge: an MQTT request becomes an `api` line on the
gateway's serial console (USB API, Awaro firmware 3.7.0+), and its `@API`
answer comes back on MQTT. The bridge keeps reading the `@LNS` stream between
and around the requests: one reader, no line lost.

Topics, under the base topic (default `lorawan2mqtt`), in the manner of
Zigbee2MQTT:

    bridge/request/api    {"transaction": "t1", "method": "GET",
                           "path": "/lns/api", "query": {"pn": 5}, "body": null}
    bridge/response/api   {"transaction": "t1", "status": "ok"|"error",
                           "code": 200, "data": <answer of the box>, "error": "..."}
    bridge/info           retained: bridge version, relay mode, the box

`path` may carry its query already URL-encoded; `query` and `body` may also be
objects, encoded here. Whoever can publish on the broker acts on the gateway:
by default only the LoRaWAN server and reading are relayed (`--relay lns`);
`--relay all` adds the system routes (settings, reboot, firmware), `--relay
off` relays nothing.
"""
import json
import re
import secrets
import string
import urllib.parse

REQUEST = "bridge/request/api"
RESPONSE = "bridge/response/api"
INFO = "bridge/info"

MODES = ("off", "lns", "all")
LINE_MAX = 1023                  # request line of the USB API, CR excluded
TIMEOUT = 20.0                   # the box gives up after 15 s; margin for the line
QUEUE_MAX = 16

# Characters that travel raw on the console (USB API specification).
_RAW = frozenset(string.ascii_letters + string.digits + "_.-~:/@!$()*,;" + "?&=%+")
_SAFE = ":/@!$()*,;~"
_ID_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")
_ANSWER_RE = re.compile(r"(\d{3})(?: (.*))?$", re.S)


class RelayError(Exception):
    """A request refused by the bridge itself: `code` is HTTP-like."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _encode_value(value):
    return urllib.parse.quote_plus("" if value is None else str(value), safe=_SAFE)


def encode_pairs(pairs):
    if isinstance(pairs, str):
        return pairs
    items = pairs.items() if isinstance(pairs, dict) else pairs
    return "&".join("%s=%s" % (_encode_value(k), _encode_value(v)) for k, v in items)


def _query(target):
    return dict(urllib.parse.parse_qsl(target.split("?", 1)[1], keep_blank_values=True)) \
        if "?" in target else {}


def refused_by_mode(method, target, mode):
    """None when `mode` lets the request through, else the reason."""
    if mode == "off":
        return "the relay is off (lorawan2mqtt --relay off)"
    if mode == "all":
        return None                              # the box applies its own USB policy
    route, q = target.split("?", 1)[0], _query(target)
    if method == "GET" and route in ("/status", "/config.json"):
        return None
    if method == "GET" and route == "/fw" and "action" not in q:
        return None
    if method == "GET" and route == "/lns/api":
        if q.get("action") == "usb" and q.get("v") != "on":
            return "turning the USB stream off would blind the bridge itself"
        return None
    return ("%s %s is a system route: start the bridge with --relay all to relay it"
            % (method, route))


def build(request, mode):
    """(method, target, body) of an MQTT request, checked. Raises RelayError."""
    if not isinstance(request, dict):
        raise RelayError(400, "the request must be a JSON object")
    method = str(request.get("method") or "GET").upper()
    if method not in ("GET", "POST"):
        raise RelayError(400, "method must be GET or POST")
    target = request.get("path")
    if not isinstance(target, str) or not target.startswith("/"):
        raise RelayError(400, "path must start with /")
    query = request.get("query")
    if query:
        if not isinstance(query, (dict, list, str)):
            raise RelayError(400, "query must be an object or a string")
        target += ("&" if "?" in target else "?") + encode_pairs(query)
    body = request.get("body")
    if body is not None:
        if method != "POST":
            raise RelayError(400, "a body needs POST")
        if not isinstance(body, (dict, list, str)):
            raise RelayError(400, "body must be an object or a string")
        body = encode_pairs(body)
    bad = sorted({c for c in target + (body or "") if c not in _RAW})
    if bad:
        raise RelayError(400, "path and body must be URL-encoded (found %s)"
                         % " ".join(repr(c) for c in bad))
    reason = refused_by_mode(method, target, mode)
    if reason:
        raise RelayError(403, reason)
    return method, target, body or None


def new_id():
    return secrets.token_hex(3)


def request_line(req_id, method, target, body=None):
    """The `api` line, checked against the 1023-character limit."""
    if not _ID_RE.match(req_id):
        raise RelayError(400, "bad request id")
    line = " ".join(["api", req_id, method, target] + ([body] if body else []))
    if len(line) > LINE_MAX:
        raise RelayError(414, "request too long for the USB API: %d characters, %d "
                              "at most" % (len(line), LINE_MAX))
    return line


def parse_answer(line, req_id):
    """(code, body) when `line` answers `req_id` (or carries the id "-" that the
    box uses when it could not read ours), else None."""
    for rid in (req_id, "-"):
        marker = "@API %s " % rid
        i = line.find(marker)
        if i >= 0:
            m = _ANSWER_RE.match(line[i + len(marker):].rstrip())
            if m:
                return int(m.group(1)), decode_body(m.group(2) or "")
    return None


def decode_body(text):
    text = (text or "").strip()
    if not text:
        return ""
    try:
        return json.JSONDecoder().raw_decode(text)[0]
    except ValueError:
        return text


def summary(method, target):
    """What the logs may show of a request: the route and the action name,
    never a value (a key or a password may sit in the query or the body)."""
    route = target.split("?", 1)[0]
    action = _query(target).get("action")
    return "%s %s%s" % (method, route, " action=%s" % action if action else "")


def response(transaction, code, data=None, error=None):
    out = {"transaction": transaction, "status": "ok" if code == 200 else "error",
           "code": code, "data": data}
    if error:
        out["error"] = error
    elif code != 200 and isinstance(data, dict) and data.get("err"):
        out["error"] = data["err"]
    return out
