"""Live HTTP concurrency benchmark against a real uvicorn server instance.

Starts uvicorn on an ephemeral localhost port backed by a temporary SQLite WAL database,
exercises core read/search endpoints under concurrent load, and prints a Markdown summary.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int((p / 100.0) * (len(s) - 1))))
    return s[idx]


def bench_endpoint(base_url: str, path: str, total: int = 240, concurrency: int = 12) -> tuple[float, float, float, float, int]:
    client = httpx.Client(base_url=base_url, timeout=10.0, limits=httpx.Limits(max_connections=32, max_keepalive_connections=32))
    # Warmup
    for _ in range(6):
        client.get(path)

    lats: list[float] = []
    errors = 0

    def hit(_: int) -> tuple[float, bool]:
        t0 = time.perf_counter()
        try:
            r = client.get(path)
            return (time.perf_counter() - t0) * 1000.0, r.status_code != 200
        except Exception:
            return (time.perf_counter() - t0) * 1000.0, True

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for ms, failed in pool.map(hit, range(total)):
            lats.append(ms)
            if failed:
                errors += 1
    elapsed = time.perf_counter() - t_start
    client.close()
    return total / elapsed, pct(lats, 50), pct(lats, 95), pct(lats, 99), errors


def main() -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="erp-http-lt-") as td:
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{Path(td) / 'load.db'}"
        env["SEED_ON_STARTUP"] = "true"
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(60):
                try:
                    if httpx.get(f"{base_url}/healthz", timeout=1.0).status_code == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            else:
                raise RuntimeError("uvicorn did not become healthy in time")

            endpoints = [
                ("/healthz", 240, 12),
                ("/api/stats", 240, 12),
                ("/api/cases", 240, 12),
                ("/api/search/knowledge?q=freight+cap+discount", 240, 12),
                ("/metrics", 240, 12),
            ]
            print("| Endpoint (`c=12`, `n=240`) | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Errors |")
            print("| --- | ---: | ---: | ---: | ---: | ---: |")
            for path, total, conc in endpoints:
                rps, p50, p95, p99, errs = bench_endpoint(base_url, path, total=total, concurrency=conc)
                print(f"| `GET {path}` | **{rps:.0f}** | {p50:.2f} | {p95:.2f} | {p99:.2f} | {errs} |")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
