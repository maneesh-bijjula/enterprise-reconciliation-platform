from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def issue_hs256_jwt(
    secret: str,
    subject: str,
    role: str,
    tenant_id: str,
    ttl_seconds: int = 3600,
) -> str:
    """Issue a standard RFC 7519 HS256 JWT using Python stdlib HMAC-SHA256."""
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": subject,
        "role": role,
        "tenant_id": tenant_id,
        "iat": now,
        "exp": now + max(60, int(ttl_seconds)),
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_hs256_jwt(secret: str, token: str) -> dict[str, Any]:
    """Verify HS256 signature and expiration; raises ValueError on any failure."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise ValueError("Malformed JWT token")
    h_b64, p_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64))
    except Exception as exc:
        raise ValueError("Invalid JWT header") from exc
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("Unsupported JWT algorithm")

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = _b64url_encode(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(expected_sig, s_b64):
        raise ValueError("Invalid JWT signature")

    try:
        payload = json.loads(_b64url_decode(p_b64))
    except Exception as exc:
        raise ValueError("Invalid JWT payload") from exc
    if not isinstance(payload, dict):
        raise ValueError("JWT payload must be an object")

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(exp) <= int(time.time()):
        raise ValueError("JWT token has expired")
    if not payload.get("sub") or not payload.get("role") or not payload.get("tenant_id"):
        raise ValueError("JWT missing required claims (sub, role, tenant_id)")
    return payload
