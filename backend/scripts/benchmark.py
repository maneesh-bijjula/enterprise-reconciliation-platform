from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Settings
from app.db import Database
from app.entity_resolution import resolve_vendor
from app.ingestion import ingest_po_csv
from app.models import Invoice, InvoiceLine, POLine, PurchaseOrder, Shipment, ShipmentLine, Vendor
from app.policy_sim import simulate_policy
from app.reconciler import reconcile_invoice
from app.retrieval import search_knowledge
from app.security import ActorContext
from app.seed import seed_demo_data


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))
    return s[idx]


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_url = f"sqlite:///{os.path.join(tmp, 'bench.db')}"
        cfg = Settings(database_url=db_url)
        db = Database(db_url)
        db.init()

        with db.session() as sess:
            seed_demo_data(sess, cfg)

            # 1. Drifted CSV ingestion throughput (1,000 rows).
            rows = ["PO_NO,VND_NM,ITEM_CODE,item_desc,ORD_QTY,UNIT_COST,TXN_DT"]
            for i in range(1000):
                rows.append(f"PO-B-{i:04d},Apex Logistics LLC,FRT-PALLET,Freight,{1 + (i % 20)},145.00,2026-12-27")
            csv_text = "\n".join(rows)
            t0 = time.perf_counter()
            batch = ingest_po_csv(sess, "acme-ops", ActorContext("bench", "admin", "acme-ops"), csv_text, "bench_1000.csv")
            csv_ms = (time.perf_counter() - t0) * 1000.0
            print(f"csv_ingest_rows={batch.ingested_rows} elapsed_ms={csv_ms:.2f} throughput_rows_per_sec={batch.ingested_rows / (csv_ms / 1000.0):.0f}")

            # 2. 1,000-invoice 3-way match reconciliation latency & throughput.
            vendor = sess.get(Vendor, "vnd-apex")
            assert vendor is not None
            match_latencies: list[float] = []
            t1 = time.perf_counter()
            for i in range(1000):
                po_num = f"PO-M-{i:04d}"
                po = PurchaseOrder(id=f"po-m-{i}", tenant_id="acme-ops", po_number=po_num, vendor_id=vendor.id, total_usd=1450.0, issued_at="2026-12-27")
                sess.add(po)
                sess.flush()
                sess.add(POLine(po_id=po.id, sku="FRT-PALLET", description="Freight", quantity=10, unit_price=145.0))
                sh = Shipment(id=f"sh-m-{i}", tenant_id="acme-ops", shipment_number=f"SHP-M-{i:04d}", po_number=po_num, vendor_id=vendor.id, carrier="FedEx", delivered=True, pod_signed_by="Dock 1", delivered_at="2026-12-27")
                sess.add(sh)
                sess.flush()
                sess.add(ShipmentLine(shipment_id=sh.id, sku="FRT-PALLET", received_qty=10, damaged_qty=0))
                m = resolve_vendor(sess, "acme-ops", "APEX LOGISTICS INC.")
                inv = Invoice(
                    id=f"inv-m-{i}",
                    tenant_id="acme-ops",
                    invoice_key=f"INV-M-{i}::{uuid.uuid4().hex[:6]}",
                    invoice_number=f"INV-M-{i:04d}",
                    po_number=po_num,
                    raw_vendor_name="APEX LOGISTICS INC.",
                    vendor_id=m.vendor.id if m.vendor else None,
                    entity_confidence=m.confidence,
                    subtotal_usd=1450.0,
                    tax_usd=0.0,
                    freight_usd=220.0 if i % 5 != 0 else 610.0,
                    total_usd=1670.0 if i % 5 != 0 else 2060.0,
                    invoice_date="2026-12-27",
                )
                sess.add(inv)
                sess.flush()
                sess.add(InvoiceLine(invoice_id=inv.id, sku="FRT-PALLET", description="Freight", quantity=10, unit_price=145.0))
                sess.flush()
                ti = time.perf_counter()
                reconcile_invoice(sess, cfg, inv)
                match_latencies.append((time.perf_counter() - ti) * 1000.0)
            sess.commit()
            rec_ms = (time.perf_counter() - t1) * 1000.0
            print(
                f"reconcile_invoices=1000 elapsed_ms={rec_ms:.2f} throughput_inv_per_sec={1000 / (rec_ms / 1000.0):.0f} "
                f"p50_ms={statistics.median(match_latencies):.2f} p95_ms={_pct(match_latencies, 95):.2f} p99_ms={_pct(match_latencies, 99):.2f}"
            )

            # 3. 50 policy sandbox replays over 1,018 invoices.
            pol_lats: list[float] = []
            for _ in range(50):
                tp = time.perf_counter()
                simulate_policy(sess, "acme-ops", 2.0, 0, 10000.0, 0.88, True)
                pol_lats.append((time.perf_counter() - tp) * 1000.0)
            print(f"policy_sim_runs=50 corpus_invoices=1018 p50_ms={statistics.median(pol_lats):.2f} p95_ms={_pct(pol_lats, 95):.2f}")

        # 4. Concurrent semantic search (200 queries across 8 threads).
        def _search_one(_i: int) -> float:
            with db.session() as s:
                ts = time.perf_counter()
                search_knowledge(s, cfg, "acme-ops", "domestic freight cap fuel surcharge 450", top_k=5)
                return (time.perf_counter() - ts) * 1000.0

        t_s = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as ex:
            s_lats = list(ex.map(_search_one, range(200)))
        s_total_ms = (time.perf_counter() - t_s) * 1000.0
        print(
            f"semantic_search_queries=200 concurrency=8 elapsed_ms={s_total_ms:.2f} qps={200 / (s_total_ms / 1000.0):.0f} "
            f"p50_ms={statistics.median(s_lats):.2f} p95_ms={_pct(s_lats, 95):.2f}"
        )


if __name__ == "__main__":
    main()
