"""The signature on every change, and the code that brings its key to a hub.

The broker isn't trusted: every device with a login for it can send there. So a hub only takes changes that are signed
with a key it shares with this Home Assistant. The formats are described on https://getmovealong.com/integrations#control
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from typing import Any

CODE_MARK = "MOVEALONG1."
CHANGE_MARK = b"movealong-change-1\n"
RESULT_MARK = b"movealong-result-1\n"


@dataclass(frozen=True)
class Broker:
    """How a hub reaches the broker."""

    address: str  # mqtts://host or mqtts://host:port
    user: str
    password: str
    certificate: str  # PEM of the authority, or empty when it is a well-known one


def new_key() -> str:
    """Return a random key."""
    return secrets.token_hex(32)


def make_code(key: str, broker: Broker) -> str:
    """Return the one text that the user copies to the website or the hub."""
    content = {
        "key": key,
        "address": broker.address,
        "user": broker.user,
        "password": broker.password,
        "certificate": broker.certificate,
    }
    return CODE_MARK + base64.urlsafe_b64encode(json.dumps(content).encode()).decode().rstrip("=")


def _sign(key: str, mark: bytes, payload: str) -> str:
    return hmac.new(bytes.fromhex(key), mark + payload.encode(), hashlib.sha256).hexdigest()


def sign_change(key: str, content: dict[str, Any]) -> str:
    """Return the message for a hub. The signature covers the text as it is sent."""
    payload = json.dumps(content, separators=(",", ":"))
    return json.dumps({"payload": payload, "signature": _sign(key, CHANGE_MARK, payload)}, separators=(",", ":"))


def read_result(key: str, message: str) -> dict[str, Any] | None:
    """Return the answer of a hub, or None when this key didn't sign it."""
    try:
        outer = json.loads(message)
        payload, signature = outer["payload"], outer["signature"]
        if not hmac.compare_digest(_sign(key, RESULT_MARK, payload).encode(), signature.encode()):
            return None
        result = json.loads(payload)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    return result if isinstance(result, dict) else None
