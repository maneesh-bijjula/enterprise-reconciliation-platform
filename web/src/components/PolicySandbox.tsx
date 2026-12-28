import { useEffect, useState } from 'react';
import { AlertTriangle, RotateCcw, Sliders } from 'lucide-react';
import { apiFetch } from '../api';
import type { PolicySimulationResult, Role } from '../types';

const DEFAULTS = {
  price_tolerance_pct: 2.0,
  qty_tolerance_units: 0,
  auto_approve_max_usd: 10000,
  min_auto_confidence: 0.88,
  enforce_contract_caps: true,
};

function fmtUSD(v: number): string {
  return v.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 });
}

function fmtPct(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

export function PolicySandbox({ role, onError }: { role: Role; onError: (msg: string) => void }) {
  const [params, setParams] = useState(DEFAULTS);
  const [result, setResult] = useState<PolicySimulationResult | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setBusy(true);
      void apiFetch<PolicySimulationResult>('/api/policy/simulate', role, {
        method: 'POST',
        body: JSON.stringify(params),
      })
        .then(setResult)
        .catch((err) => onError(err instanceof Error ? err.message : 'Policy simulation failed'))
        .finally(() => setBusy(false));
    }, 150);
    return () => window.clearTimeout(timer);
  }, [params, role, onError]);

  const sim = result?.simulated;
  const base = result?.baseline;
  const leaked = sim && sim.false_approval_rate > 0;

  return (
    <div className="space-y-5">
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="space-y-4 rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5 lg:col-span-5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-sky-400" />
              <h2 className="text-sm font-semibold text-white">Policy Tuning Controls</h2>
            </div>
            <button
              type="button"
              onClick={() => setParams(DEFAULTS)}
              className="inline-flex cursor-pointer items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-300 hover:border-slate-500"
            >
              <RotateCcw className="h-3 w-3" />
              Reset
            </button>
          </div>

          <p className="text-xs text-slate-400">
            Replays all tenant invoices non-destructively against hypothetical thresholds. Try raising price tolerance to 20% and disabling contract caps to observe false-approval leakage.
          </p>

          <label className="block space-y-1.5 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-300">Price Variance Tolerance</span>
              <span className="font-mono text-sky-300">{params.price_tolerance_pct.toFixed(1)}%</span>
            </div>
            <input
              aria-label="Price variance tolerance percent"
              type="range"
              min={0}
              max={25}
              step={0.5}
              value={params.price_tolerance_pct}
              onChange={(e) => setParams((p) => ({ ...p, price_tolerance_pct: Number(e.target.value) }))}
              className="w-full accent-sky-400"
            />
          </label>

          <label className="block space-y-1.5 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-300">Quantity Variance Tolerance</span>
              <span className="font-mono text-sky-300">{params.qty_tolerance_units} unit(s)</span>
            </div>
            <input
              aria-label="Quantity variance tolerance units"
              type="range"
              min={0}
              max={20}
              step={1}
              value={params.qty_tolerance_units}
              onChange={(e) => setParams((p) => ({ ...p, qty_tolerance_units: Number(e.target.value) }))}
              className="w-full accent-sky-400"
            />
          </label>

          <label className="block space-y-1.5 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-300">Auto-Approve Cap (USD)</span>
              <span className="font-mono text-sky-300">{fmtUSD(params.auto_approve_max_usd)}</span>
            </div>
            <input
              aria-label="Auto-approve cap in USD"
              type="range"
              min={0}
              max={25000}
              step={500}
              value={params.auto_approve_max_usd}
              onChange={(e) => setParams((p) => ({ ...p, auto_approve_max_usd: Number(e.target.value) }))}
              className="w-full accent-sky-400"
            />
          </label>

          <label className="block space-y-1.5 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-300">Min Auto-Approve Confidence</span>
              <span className="font-mono text-sky-300">{fmtPct(params.min_auto_confidence)}</span>
            </div>
            <input
              aria-label="Minimum auto-approve confidence"
              type="range"
              min={0.5}
              max={1.0}
              step={0.02}
              value={params.min_auto_confidence}
              onChange={(e) => setParams((p) => ({ ...p, min_auto_confidence: Number(e.target.value) }))}
              className="w-full accent-sky-400"
            />
          </label>

          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-xs">
            <span className="text-slate-200">Enforce Contract Price &amp; Freight Caps</span>
            <input
              type="checkbox"
              checked={params.enforce_contract_caps}
              onChange={(e) => setParams((p) => ({ ...p, enforce_contract_caps: e.target.checked }))}
              className="h-4 w-4 accent-emerald-400"
            />
          </label>
        </div>

        <div className="space-y-4 rounded-2xl border border-slate-800/80 bg-slate-900/60 p-5 lg:col-span-7">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Baseline vs. Simulated Impact</h2>
            <span className="text-[11px] font-mono text-slate-400">{busy ? 'simulating…' : 'live replay'}</span>
          </div>

          {leaked && sim && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <div>
                <div className="font-semibold">Safety Gate Violated — False Approvals Detected</div>
                <div>
                  These thresholds would auto-approve known exceptions ({fmtPct(sim.false_approval_rate)} false-approval rate,{' '}
                  <span className="font-mono font-semibold">{fmtUSD(sim.dollars_at_risk_leaked)}</span> leaked exposure).
                </div>
              </div>
            </div>
          )}

          {base && sim && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <CompareCard
                label="Auto-Clear Rate"
                base={fmtPct(base.auto_resolution_rate)}
                next={fmtPct(sim.auto_resolution_rate)}
                accent="text-sky-300"
              />
              <CompareCard
                label="False Approvals"
                base={fmtPct(base.false_approval_rate)}
                next={fmtPct(sim.false_approval_rate)}
                accent={sim.false_approval_rate > 0 ? 'text-rose-300' : 'text-emerald-300'}
              />
              <CompareCard
                label="Leaked Exposure"
                base={fmtUSD(base.dollars_at_risk_leaked)}
                next={fmtUSD(sim.dollars_at_risk_leaked)}
                accent={sim.dollars_at_risk_leaked > 0 ? 'text-rose-300' : 'text-emerald-300'}
              />
              <CompareCard
                label="Hours Saved"
                base={`${base.estimated_hours_saved}h`}
                next={`${sim.estimated_hours_saved}h`}
                accent="text-emerald-300"
              />
            </div>
          )}

          <div className="overflow-x-auto rounded-xl border border-slate-800">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-950 text-[11px] text-slate-400">
                <tr>
                  <th className="px-3 py-2">Invoice</th>
                  <th className="px-3 py-2">Change</th>
                  <th className="px-3 py-2">Baseline</th>
                  <th className="px-3 py-2">Simulated</th>
                  <th className="px-3 py-2 text-right">Exposure</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80 font-mono text-[11px]">
                {result && result.deltas.length === 0 && (
                  <tr>
                    <td colSpan={5} className="px-3 py-6 text-center font-sans text-xs text-slate-500">
                      No routing changes compared to production baseline.
                    </td>
                  </tr>
                )}
                {result?.deltas.map((d) => (
                  <tr key={d.case_id}>
                    <td className="px-3 py-2 text-white">{d.invoice_number}</td>
                    <td className="px-3 py-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] ${
                          d.change_type === 'leaked_exception'
                            ? 'bg-rose-500/20 text-rose-300'
                            : d.change_type === 'newly_auto_approved'
                              ? 'bg-emerald-500/20 text-emerald-300'
                              : 'bg-amber-500/20 text-amber-300'
                        }`}
                      >
                        {d.change_type.replace(/_/g, ' ')}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-slate-400">{d.baseline_decision}</td>
                    <td className="px-3 py-2 text-slate-100">{d.simulated_decision}</td>
                    <td className="px-3 py-2 text-right text-amber-300">{fmtUSD(d.exposure_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

function CompareCard({ label, base, next, accent }: { label: string; base: string; next: string; accent: string }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
      <div className="text-[11px] text-slate-400">{label}</div>
      <div className={`mt-1 font-mono text-base font-semibold ${accent}`}>{next}</div>
      <div className="text-[10px] text-slate-500">base {base}</div>
    </div>
  );
}
