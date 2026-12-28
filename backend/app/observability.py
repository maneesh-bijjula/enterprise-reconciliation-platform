from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ExceptionCase, OutboxEvent, QuarantineRecord

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
_ID_SEG_RE = re.compile(r"/(?:case|act|inv|po|batch|qr|pol|obx)-[a-f0-9]+|/[0-9]+", re.I)

logger = logging.getLogger("reconciliation.access")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def normalize_metric_path(path: str) -> str:
    if path.startswith("/assets/"):
        return "/assets/*"
    return _ID_SEG_RE.sub("/:id", path)


class MetricsRegistry:
    """Thread-safe in-process Prometheus metrics exporter (exposition format 0.0.4)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total: dict[tuple[str, str, int], int] = {}
        self._dur_buckets: dict[float, int] = dict.fromkeys(_BUCKETS, 0)
        self._dur_inf: int = 0
        self._dur_sum: float = 0.0
        self._dur_count: int = 0

    def observe_request(self, method: str, path: str, status: int, duration_s: float) -> None:
        norm = normalize_metric_path(path)
        key = (method.upper(), norm, int(status))
        with self._lock:
            self._requests_total[key] = self._requests_total.get(key, 0) + 1
            for b in _BUCKETS:
                if duration_s <= b:
                    self._dur_buckets[b] += 1
            self._dur_inf += 1
            self._dur_sum += duration_s
            self._dur_count += 1

    def render_prometheus(self, session: Session) -> str:
        lines: list[str] = [
            "# HELP reconcile_http_requests_total Total HTTP requests handled.",
            "# TYPE reconcile_http_requests_total counter",
        ]
        with self._lock:
            for (method, path, status), count in sorted(self._requests_total.items()):
                lines.append(
                    f'reconcile_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {count}'
                )
            lines.append("# HELP reconcile_http_request_duration_seconds Request latency histogram.")
            lines.append("# TYPE reconcile_http_request_duration_seconds histogram")
            for b in _BUCKETS:
                lines.append(f'reconcile_http_request_duration_seconds_bucket{{le="{b}"}} {self._dur_buckets[b]}')
            lines.append(f'reconcile_http_request_duration_seconds_bucket{{le="+Inf"}} {self._dur_inf}')
            lines.append(f"reconcile_http_request_duration_seconds_sum {self._dur_sum:.6f}")
            lines.append(f"reconcile_http_request_duration_seconds_count {self._dur_count}")

        # Live DB gauges & counters.
        decision_rows = session.execute(
            select(ExceptionCase.decision, func.count(ExceptionCase.id)).group_by(ExceptionCase.decision)
        ).all()
        lines.append("# HELP reconcile_cases_total Total reconciled invoices by routing decision.")
        lines.append("# TYPE reconcile_cases_total gauge")
        for decision, cnt in decision_rows:
            lines.append(f'reconcile_cases_total{{decision="{decision}"}} {cnt}')

        injections = session.execute(
            select(func.count(ExceptionCase.id)).where(ExceptionCase.prompt_injection_blocked.is_(True))
        ).scalar_one()
        lines.append("# HELP reconcile_prompt_injections_blocked_total Total indirect prompt injections blocked.")
        lines.append("# TYPE reconcile_prompt_injections_blocked_total gauge")
        lines.append(f"reconcile_prompt_injections_blocked_total {injections}")

        quarantine_open = session.execute(
            select(func.count(QuarantineRecord.id)).where(QuarantineRecord.resolved.is_(False))
        ).scalar_one()
        lines.append("# HELP reconcile_quarantine_open Open dead-letter quarantine rows.")
        lines.append("# TYPE reconcile_quarantine_open gauge")
        lines.append(f"reconcile_quarantine_open {quarantine_open}")

        outbox_rows = session.execute(
            select(OutboxEvent.status, func.count(OutboxEvent.id)).group_by(OutboxEvent.status)
        ).all()
        lines.append("# HELP reconcile_outbox_events_total Transactional outbox events by delivery state.")
        lines.append("# TYPE reconcile_outbox_events_total gauge")
        for st, cnt in outbox_rows:
            lines.append(f'reconcile_outbox_events_total{{status="{st}"}} {cnt}')

        return "\n".join(lines) + "\n"


def log_access(
    request_id: str,
    method: str,
    path: str,
    status: int,
    duration_ms: float,
    tenant_id: str = "",
    actor_role: str = "",
) -> None:
    record: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "level": "INFO" if status < 400 else ("WARNING" if status < 500 else "ERROR"),
        "request_id": request_id,
        "method": method,
        "path": path,
        "status": status,
        "duration_ms": round(duration_ms, 2),
    }
    if tenant_id:
        record["tenant_id"] = tenant_id
    if actor_role:
        record["actor_role"] = actor_role
    logger.info(json.dumps(record, separators=(",", ":")))


def monotonic_ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000.0
