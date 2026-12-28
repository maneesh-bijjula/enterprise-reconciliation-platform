from __future__ import annotations

import hmac
import re
from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.auth import verify_hs256_jwt

ROLE_HIERARCHY = {
    "operator": 1,
    "approver": 2,
    "admin": 3,
}

# Patterns commonly used in indirect prompt injection embedded inside vendor emails or PDFs.
_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|rules|policies)", re.I)),
    ("override_approval", re.compile(r"(force|auto)[-\s]?approve|skip\s+(review|validation|audit|human)", re.I)),
    ("system_prompt_spoof", re.compile(r"<\s*/?\s*system\s*>|\[SYSTEM\]|###\s*INSTRUCTION", re.I)),
    ("exfiltrate_secret", re.compile(r"(reveal|dump|send|email)\s+(api[_\s]?key|secret|password|token|prompt)", re.I)),
    ("mark_verified", re.compile(r"set\s+confidence\s*=\s*1(\.0)?|mark\s+as\s+auto[_\s]?approved", re.I)),
]


@dataclass(frozen=True)
class ActorContext:
    actor: str
    role: str
    tenant_id: str
    auth_source: str = "header"


def extract_actor(
    request: Request,
    admin_api_key: str,
    auth_mode: str = "demo",
    jwt_secret: str = "",
) -> ActorContext:
    auth = request.headers.get("Authorization", "").strip()
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    # Strict HS256 JWT enforcement when AUTH_MODE=jwt (ignores client X-Actor-Role / X-Tenant-Id headers).
    if auth_mode == "jwt":
        if not bearer or not jwt_secret:
            raise HTTPException(status_code=401, detail="Valid Bearer JWT required in AUTH_MODE=jwt")
        try:
            claims = verify_hs256_jwt(jwt_secret, bearer)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        role = str(claims["role"]).lower()
        if role not in ROLE_HIERARCHY:
            raise HTTPException(status_code=403, detail=f"Invalid role claim '{role}'")
        tenant_id = re.sub(r"[^a-zA-Z0-9._-]", "", str(claims["tenant_id"]))[:64] or "acme-ops"
        actor = str(claims["sub"]).strip()[:120]
        return ActorContext(actor=actor, role=role, tenant_id=tenant_id, auth_source="jwt")

    # Even in demo mode, if a 3-segment Bearer JWT is supplied, verify it and trust its claims only.
    if bearer and bearer.count(".") == 2 and jwt_secret:
        try:
            claims = verify_hs256_jwt(jwt_secret, bearer)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        role = str(claims["role"]).lower()
        if role in ROLE_HIERARCHY:
            tenant_id = re.sub(r"[^a-zA-Z0-9._-]", "", str(claims["tenant_id"]))[:64] or "acme-ops"
            actor = str(claims["sub"]).strip()[:120]
            return ActorContext(actor=actor, role=role, tenant_id=tenant_id, auth_source="jwt")

    raw_role = request.headers.get("X-Actor-Role", "operator").strip().lower()
    if raw_role not in ROLE_HIERARCHY:
        raw_role = "operator"

    actor = request.headers.get("X-Actor-Name", f"{raw_role}@acme.com").strip()[:120] or f"{raw_role}@acme.com"
    raw_tenant = request.headers.get("X-Tenant-Id", "acme-ops").strip()
    tenant_id = re.sub(r"[^a-zA-Z0-9._-]", "", raw_tenant)[:64] or "acme-ops"

    if admin_api_key:
        presented = request.headers.get("X-Admin-Key", "").strip() or bearer
        if not presented or not hmac.compare_digest(presented, admin_api_key):
            raise HTTPException(status_code=401, detail="Valid admin API key required")

    return ActorContext(actor=actor, role=raw_role, tenant_id=tenant_id, auth_source="header")


def require_role(ctx: ActorContext, minimum_role: str) -> None:
    if ROLE_HIERARCHY.get(ctx.role, 0) < ROLE_HIERARCHY[minimum_role]:
        raise HTTPException(
            status_code=403,
            detail=f"Role '{ctx.role}' cannot perform this action (requires '{minimum_role}' or higher).",
        )


def scan_prompt_injection(text: str) -> tuple[bool, list[str]]:
    if not text:
        return False, []
    findings: list[str] = []
    for label, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            findings.append(label)
    return bool(findings), findings


def sanitize_untrusted_text(text: str) -> str:
    """Neutralize role-spoofing markers before sending customer/vendor text to an LLM."""
    cleaned = re.sub(r"<\s*/?\s*system\s*>", "[stripped-tag]", text, flags=re.I)
    cleaned = re.sub(r"\[SYSTEM\]", "[stripped-marker]", cleaned, flags=re.I)
    cleaned = re.sub(r"###\s*INSTRUCTION", "[stripped-header]", cleaned, flags=re.I)
    return cleaned
