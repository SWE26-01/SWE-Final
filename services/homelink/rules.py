"""What may cross the homelink, and the frames that carry it. Both ends check every request here:
the relay (cloud) before it forwards, the bridge (home) before it calls anything, so a cloud service
that is compromised, or a relay that is wrong, still reaches nothing else at home.

Only this crosses (agents made in Studio run in the cloud, so nothing else at home is needed):
  root agent (LG Home Agent)  POST /plugins/a2a/a2a/v1 (A2A), GET its Agent Card
  home runner                 POST /chat, for the root agent only (the body names it)
  Device Gateway              GET /devices (read only; the Gateway checks the dashboard token)

Frames are UTF-8 JSON text, at most MAX_FRAME bytes each:

  bridge -> relay   {"t": "hello", "token": HOME_LINK_TOKEN, "v": 1}  first frame, else close 4401
  relay -> bridge   {"t": "welcome", "v": 1}
  relay -> bridge   {"t": "req", "id", "port", "method", "path", "q", "h", "body"|"b64", "timeout"}
  bridge -> relay   {"t": "res", "id", "status", "h", "body" | "b64"}
  either way        {"t": "ping"} -> {"t": "pong"}  (the bridge pings every PING_INTERVAL seconds)

`port` is the home's own port (root 19040, runner 18700, Gateway 8100), whatever port the relay
listened on. A body is UTF-8 text in `body`, anything else base64 in `b64`. Only the
REQUEST_HEADERS / RESPONSE_HEADERS cross. Logs name the port, the method, the rule's path, the
status and the duration: never a body, a header value, a query string or a token.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from homeconfig import HomeConfig

log = logging.getLogger("homelink")

VERSION = 1
MAX_FRAME = 2 * 1024 * 1024  # bytes of one WebSocket message, both ways
MAX_BODY = 1024 * 1024  # request or response body; base64 of it still fits in MAX_FRAME
MAX_INFLIGHT = 64  # requests waiting for the home at once
MAX_HEADER = 8192  # characters of one forwarded header value
PING_INTERVAL = 15.0  # seconds between the bridge's pings
IDLE_TIMEOUT = 3 * PING_INTERVAL  # a side that hears nothing for this long drops the socket
HELLO_TIMEOUT = 10.0  # seconds the relay waits for the hello
MIN_TOKEN = 16  # characters of HOME_LINK_TOKEN

CLOSE_UNAUTHORIZED = 4401  # bad or missing hello
CLOSE_IDLE = 4408  # no frame for IDLE_TIMEOUT
CLOSE_REPLACED = 4409  # a newer bridge connected

# The home's ports. The root agent's comes from config/agents.yaml (HomePorts.from_config).
DEFAULT_ROOT_PORT = 19040
RUNNER_PORT = 18700  # the home runner's control API (POST /chat)
GATEWAY_PORT = 8100  # Device Gateway
ROOT_ID = "root"  # the root agent's id (config/agents.yaml)

REQUEST_HEADERS = ("authorization", "content-type", "accept", "a2a-version")
RESPONSE_HEADERS = ("content-type", "a2a-version")

CARD = "/plugins/a2a/.well-known/agent-card.json"
_QUERY = re.compile(r"[A-Za-z0-9._~%&=+,:-]{0,512}")


@dataclass(frozen=True)
class HomePorts:
    """Which home port plays which role."""

    root: int = DEFAULT_ROOT_PORT

    @classmethod
    def from_config(cls, config: HomeConfig) -> HomePorts:
        root = config.callers.get(ROOT_ID)
        port = urlsplit(root.url).port if root is not None and root.url else None
        return cls(root=port or DEFAULT_ROOT_PORT)

    def role(self, port: object) -> str | None:
        if not isinstance(port, int) or isinstance(port, bool):
            return None
        return {self.root: "root", RUNNER_PORT: "runner", GATEWAY_PORT: "gateway"}.get(port)


def _chat_with_root(ports: HomePorts, body: bytes) -> bool:
    """The runner's /chat body ({id, port, session, message}) must name the root agent."""
    try:
        data = json.loads(body)
    except ValueError:
        return False
    if not isinstance(data, dict) or data.get("id") != ROOT_ID:
        return False
    return "port" not in data or data["port"] == ports.root


@dataclass(frozen=True)
class Rule:
    role: str  # which home port: root | runner | gateway
    method: str
    path: str  # exact; also what the logs show
    timeout: float  # seconds the home may take to answer
    body: Callable[[HomePorts, bytes], bool] | None = None  # extra check of the request body


RULES = (
    Rule("root", "POST", "/plugins/a2a/a2a/v1", 30),  # cloud agents ask LG Home Agent (A2A)
    Rule("root", "GET", CARD, 10),
    Rule("runner", "POST", "/chat", 185, body=_chat_with_root),  # people chat with LG Home Agent
    Rule("gateway", "GET", "/devices", 10),  # read only: no device command crosses
)


def allowed(
    ports: HomePorts, port: object, method: object, path: object, query: object = ""
) -> Rule | None:
    """The rule that lets `method path?query` through to home port `port`, else None. Check the
    body with body_allowed() too."""
    role = ports.role(port)
    if role is None or not isinstance(query, str) or not _QUERY.fullmatch(query):
        return None
    for rule in RULES:
        if rule.role == role and rule.method == method and rule.path == path:
            return rule
    return None


def body_allowed(rule: Rule, ports: HomePorts, body: bytes) -> bool:
    return rule.body is None or rule.body(ports, body)


def pick_headers(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]], names: tuple[str, ...]
) -> dict[str, str]:
    """The headers in `names` (lower-cased), dropping odd values; everything else stays behind."""
    items = headers.items() if isinstance(headers, Mapping) else headers
    out: dict[str, str] = {}
    for name, value in items:
        key = name.lower() if isinstance(name, str) else ""
        if (
            key in names
            and isinstance(value, str)
            and len(value) <= MAX_HEADER
            and "\r" not in value
            and "\n" not in value
        ):
            out[key] = value
    return out


def dumps(frame: dict[str, Any]) -> str:
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False)


def pack(frame: dict[str, Any], body: bytes = b"") -> str | None:
    """`frame` as JSON text with `body` (as UTF-8 text when it is, else base64), or None when the
    result would be larger than MAX_FRAME."""
    candidates: list[tuple[str, str]] = []
    try:
        candidates.append(("body", body.decode("utf-8")))
    except UnicodeDecodeError:
        pass
    candidates.append(("b64", base64.b64encode(body).decode("ascii")))
    for key, value in candidates:
        text = dumps({**frame, key: value})
        if len(text.encode("utf-8")) <= MAX_FRAME:
            return text
    return None


def unpack_body(frame: Mapping[str, Any]) -> bytes | None:
    """The body of a req/res frame; None if it is malformed."""
    text, b64 = frame.get("body"), frame.get("b64")
    try:
        if b64 is None and text is None:
            return b""
        if b64 is None and isinstance(text, str):
            return text.encode("utf-8")
        if text is None and isinstance(b64, str):
            return base64.b64decode(b64, validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return None
    return None


def problem(status: int, reason_code: str) -> tuple[int, dict[str, str], bytes]:
    """An error answer in the services' shape: {"detail": {"reason_code": ...}}."""
    body = json.dumps({"detail": {"reason_code": reason_code}}).encode()
    return status, {"content-type": "application/json"}, body


def quiet_libraries() -> None:
    """Library loggers that would print URLs with query strings (httpx) or frames (websockets)
    stay at WARNING."""
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)


def log_request(
    side: str, port: object, method: object, rule: Rule | None, status: int, started: float
) -> None:
    """One line per request: port, method, the rule's path, status, duration. Nothing else."""
    pattern = rule.path if rule is not None else "(not allowed)"
    shown_method = (
        method if isinstance(method, str) and method.isalpha() and len(method) <= 10 else "?"
    )
    shown_port = port if isinstance(port, int) and not isinstance(port, bool) else "?"
    ms = (time.monotonic() - started) * 1000
    log.info("%s %s %s %s -> %d %.0fms", side, shown_port, shown_method, pattern, status, ms)
