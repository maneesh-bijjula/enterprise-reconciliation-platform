from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Vendor, VendorAlias

_LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "plc",
    "lp",
    "gmbh",
    "group",
    "holdings",
    "international",
    "intl",
    "usa",
}

_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_SPACE_RE = re.compile(r"\s+")


def normalize_vendor_name(raw: str) -> str:
    lowered = _PUNCT_RE.sub(" ", raw.strip().lower())
    tokens = [t for t in _SPACE_RE.sub(" ", lowered).split() if t and t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


@dataclass(frozen=True)
class MatchResult:
    vendor: Vendor | None
    confidence: float
    method: str  # exact_alias, exact_canonical, fuzzy_match, unresolved


def _score(norm_query: str, norm_candidate: str) -> float:
    if not norm_query or not norm_candidate:
        return 0.0
    if norm_query == norm_candidate:
        return 1.0
    seq_ratio = SequenceMatcher(None, norm_query, norm_candidate).ratio()
    qt = set(norm_query.split())
    ct = set(norm_candidate.split())
    jaccard = len(qt & ct) / len(qt | ct) if (qt | ct) else 0.0
    return round(0.55 * seq_ratio + 0.45 * jaccard, 4)


def resolve_vendor(
    session: Session,
    tenant_id: str,
    raw_name: str,
    auto_link_threshold: float = 0.84,
) -> MatchResult:
    norm = normalize_vendor_name(raw_name)
    if not norm:
        return MatchResult(vendor=None, confidence=0.0, method="unresolved")

    # 1. Exact alias lookup.
    alias = session.execute(
        select(VendorAlias).where(
            VendorAlias.tenant_id == tenant_id,
            VendorAlias.normalized_alias == norm,
        )
    ).scalar_one_or_none()
    if alias is not None:
        vendor = session.get(Vendor, alias.vendor_id)
        if vendor is not None:
            return MatchResult(vendor=vendor, confidence=1.0, method="exact_alias")

    # 2. Scan tenant vendors + aliases for fuzzy entity match (eager-loaded to avoid N+1 queries).
    vendors = (
        session.execute(
            select(Vendor).where(Vendor.tenant_id == tenant_id).options(selectinload(Vendor.aliases))
        )
        .scalars()
        .all()
    )
    best_vendor: Vendor | None = None
    best_score = 0.0
    exact_canonical = False

    for vendor in vendors:
        canon_norm = normalize_vendor_name(vendor.canonical_name)
        sc = _score(norm, canon_norm)
        if sc > best_score:
            best_score = sc
            best_vendor = vendor
            exact_canonical = norm == canon_norm
        for a in vendor.aliases:
            asc = _score(norm, a.normalized_alias)
            if asc > best_score:
                best_score = asc
                best_vendor = vendor
                exact_canonical = False

    if best_vendor is not None and exact_canonical:
        session.add(
            VendorAlias(
                tenant_id=tenant_id,
                vendor_id=best_vendor.id,
                raw_name=raw_name,
                normalized_alias=norm,
                source="auto_exact",
                confidence=1.0,
            )
        )
        session.flush()
        return MatchResult(vendor=best_vendor, confidence=1.0, method="exact_canonical")

    if best_vendor is not None and best_score >= auto_link_threshold:
        # Persist resolved alias for instant deterministic resolution on future batches.
        existing = session.execute(
            select(VendorAlias).where(
                VendorAlias.tenant_id == tenant_id,
                VendorAlias.normalized_alias == norm,
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                VendorAlias(
                    tenant_id=tenant_id,
                    vendor_id=best_vendor.id,
                    raw_name=raw_name,
                    normalized_alias=norm,
                    source="fuzzy_resolved",
                    confidence=best_score,
                )
            )
            session.flush()
        return MatchResult(vendor=best_vendor, confidence=best_score, method="fuzzy_match")

    return MatchResult(vendor=None, confidence=round(best_score, 4), method="unresolved")
