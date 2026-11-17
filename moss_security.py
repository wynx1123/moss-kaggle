"""Shared, versioned authentication for tunnel discovery and gateway identity."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time

MAX_AGE = 12 * 3600
TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
HEX_ID = re.compile(r"[a-f0-9]{32}")


def _mac(key: str, purpose: str, value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac.new(key.encode(), (purpose + "\n" + raw).encode(), hashlib.sha256).hexdigest()


def sign_discovery(url: str, kernel: str, instance: str, key: str, now: int | None = None) -> dict:
    if not key or not TUNNEL_URL.fullmatch(url) or not HEX_ID.fullmatch(instance):
        raise ValueError("invalid discovery configuration")
    payload = {"version": 1, "url": url, "kernel": kernel, "instance": instance,
               "issued_at": int(time.time() if now is None else now), "nonce": secrets.token_hex(16)}
    return {**payload, "signature": _mac(key, "moss-discovery-v1", payload)}


def verify_discovery(message: object, kernel: str, key: str, now: int | None = None) -> dict | None:
    if not key or not isinstance(message, dict):
        return None
    fields = {"version", "url", "kernel", "instance", "issued_at", "nonce", "signature"}
    if set(message) != fields:
        return None
    payload = {k: v for k, v in message.items() if k != "signature"}
    if (type(payload["version"]) is not int or payload["version"] != 1
            or payload["kernel"] != kernel or type(payload["issued_at"]) is not int):
        return None
    for field in ("url", "instance", "nonce"):
        if not isinstance(payload[field], str):
            return None
    if not TUNNEL_URL.fullmatch(payload["url"]):
        return None
    if not all(HEX_ID.fullmatch(payload[k]) for k in ("instance", "nonce")):
        return None
    age = int(time.time() if now is None else now) - payload["issued_at"]
    signature = message["signature"]
    if age < -300 or age > MAX_AGE or not isinstance(signature, str):
        return None
    try:
        valid = hmac.compare_digest(signature, _mac(key, "moss-discovery-v1", payload))
    except (TypeError, ValueError):
        return None
    return payload if valid else None


def identity_proof(challenge: str, instance: str, kernel: str, key: str) -> dict:
    if not key or not HEX_ID.fullmatch(challenge):
        raise ValueError("invalid identity challenge")
    payload = {"challenge": challenge, "instance": instance, "kernel": kernel}
    return {**payload, "proof": _mac(key, "moss-identity-v1", payload)}


def verify_identity(response: object, challenge: str, kernel: str, key: str,
                    instance: str | None = None) -> bool:
    if not key or not isinstance(response, dict):
        return False
    if set(response) != {"challenge", "instance", "kernel", "proof"}:
        return False
    if response["challenge"] != challenge or response["kernel"] != kernel:
        return False
    got_instance = response["instance"]
    if not isinstance(got_instance, str) or not HEX_ID.fullmatch(got_instance):
        return False
    if instance is not None and got_instance != instance:
        return False
    expected = identity_proof(challenge, got_instance, kernel, key)["proof"]
    try:
        return hmac.compare_digest(response["proof"], expected)
    except (TypeError, ValueError):
        return False
