from __future__ import annotations

import os
from dataclasses import dataclass, field


def _get_float(key: str, default: float) -> float:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _split_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    port: int = field(default_factory=lambda: _get_int("PORT", 8000))
    data_dir: str = field(default_factory=lambda: os.getenv("DATA_DIR", "./data").strip() or "./data")
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/reconciliation.db").strip()
        or "sqlite:///./data/reconciliation.db"
    )
    llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", "").strip().rstrip("/"))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", "").strip())
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini")
    llm_embedding_model: str = field(default_factory=lambda: os.getenv("LLM_EMBEDDING_MODEL", "").strip())

    # Reconciliation policy thresholds
    price_tolerance_pct: float = field(default_factory=lambda: _get_float("PRICE_TOLERANCE_PCT", 2.0))
    qty_tolerance_units: int = field(default_factory=lambda: _get_int("QTY_TOLERANCE_UNITS", 0))
    auto_approve_max_usd: float = field(default_factory=lambda: _get_float("AUTO_APPROVE_MAX_USD", 10000.0))
    maker_checker_threshold_usd: float = field(
        default_factory=lambda: _get_float("MAKER_CHECKER_THRESHOLD_USD", 15000.0)
    )
    min_auto_confidence: float = field(default_factory=lambda: _get_float("MIN_AUTO_CONFIDENCE", 0.88))

    # Security & Auth
    admin_api_key: str = field(default_factory=lambda: os.getenv("ADMIN_API_KEY", "").strip())
    auth_mode: str = field(default_factory=lambda: (os.getenv("AUTH_MODE", "demo").strip().lower() or "demo"))
    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", "dev-sandbox-secret-change-in-prod").strip())
    jwt_ttl_seconds: int = field(default_factory=lambda: _get_int("JWT_TTL_SECONDS", 3600))
    allowed_origins: list[str] = field(default_factory=lambda: _split_csv(os.getenv("ALLOWED_ORIGINS", "")))

    # Transactional Outbox / ERP Webhook
    erp_webhook_url: str = field(default_factory=lambda: os.getenv("ERP_WEBHOOK_URL", "").strip())
    erp_webhook_secret: str = field(
        default_factory=lambda: os.getenv("ERP_WEBHOOK_SECRET", "erp-webhook-hmac-secret").strip()
    )
    outbox_worker_enabled: bool = field(
        default_factory=lambda: os.getenv("OUTBOX_WORKER_ENABLED", "false").strip().lower() in ("1", "true", "yes")
    )


def load_settings() -> Settings:
    return Settings()
