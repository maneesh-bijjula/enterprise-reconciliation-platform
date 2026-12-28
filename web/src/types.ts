export type Role = 'operator' | 'approver' | 'admin';

export interface Stats {
  total_invoices: number;
  auto_approved: number;
  open_exceptions: number;
  resolved_by_human: number;
  quarantined_records: number;
  total_exposure_usd: number;
  dollars_protected_usd: number;
  auto_resolution_rate: number;
  estimated_hours_saved: number;
  prompt_injections_blocked: number;
  exception_breakdown: Record<string, number>;
  llm_mode: string;
  database_dialect: string;
}

export interface Citation {
  source: string;
  quote: string;
  relevance: string;
  grounded: boolean;
}

export interface DiffLine {
  sku: string;
  description: string;
  po_qty: number | null;
  received_qty: number | null;
  invoiced_qty: number;
  po_unit_price: number | null;
  invoiced_unit_price: number;
  line_total: number;
  flags: string[];
}

export interface ExceptionCase {
  id: string;
  invoice_id: string;
  invoice_number: string;
  po_number: string;
  raw_vendor_name: string;
  resolved_vendor_name: string | null;
  entity_confidence: number;
  invoice_total_usd: number;
  invoice_date: string;
  decision: 'auto_approve' | 'hitl_review' | string;
  status: string;
  severity: 'low' | 'medium' | 'high' | 'critical' | string;
  exception_codes: string[];
  exposure_usd: number;
  confidence: number;
  summary: string;
  evidence_diff: {
    po_number: string;
    po_total_usd: number | null;
    invoice_number: string;
    invoice_total_usd: number;
    subtotal_usd: number;
    tax_usd: number;
    freight_usd: number;
    delivered: boolean;
    pod_signed_by: string | null;
    lines: DiffLine[];
  };
  citations: Citation[];
  recommended_action: string;
  ai_provider: string;
  extraction_latency_ms: number;
  extraction_cost_usd: number;
  prompt_injection_blocked: boolean;
  assigned_role: string;
  evidence_doc: {
    id: string;
    title: string;
    sender: string;
    body: string;
    injection_flagged: boolean;
    injection_findings: string[];
  } | null;
  lineage: Record<string, unknown>;
  approvals?: Array<{
    actor: string;
    actor_role: string;
    decision: string;
    note: string;
    created_at: string;
  }>;
  created_at: string;
}

export interface PolicyVersionItem {
  id: string;
  version: number;
  name: string;
  status: 'draft' | 'active' | 'archived' | string;
  price_tolerance_pct: number;
  qty_tolerance_units: number;
  auto_approve_max_usd: number;
  maker_checker_threshold_usd: number;
  min_auto_confidence: number;
  enforce_contract_caps: boolean;
  notes: string;
  created_by: string;
  promoted_by: string;
  created_at: string;
  promoted_at: string;
}

export interface OutboxEventItem {
  id: string;
  event_type: string;
  aggregate_id: string;
  idempotency_key: string;
  target_url: string;
  signature_sha256: string;
  status: 'pending' | 'retry' | 'delivered' | 'dead_letter' | string;
  attempts: number;
  max_attempts: number;
  last_error: string;
  next_attempt_at: string;
  delivered_at: string;
  created_at: string;
}

export interface IngestionBatch {
  id: string;
  connector: string;
  filename: string;
  status: string;
  total_rows: number;
  ingested_rows: number;
  deduped_rows: number;
  quarantined_rows: number;
  schema_drift: {
    raw_columns: string[];
    remapped_aliases: Record<string, string>;
    unknown_columns: string[];
    missing_required: string[];
    drift_detected: boolean;
  };
  duration_ms: number;
  created_at: string;
}

export interface QuarantineRecord {
  id: string;
  batch_id: string;
  connector: string;
  row_number: number;
  reason: string;
  raw_payload: Record<string, unknown>;
  resolved: boolean;
  resolution_note?: string;
  resolved_by?: string;
  created_at: string;
}

export interface KnowledgeMatch {
  id: string;
  chunk_type: 'contract_clause' | 'resolved_case' | string;
  source_id: string;
  vendor_id: string | null;
  title: string;
  content: string;
  source_doc: string;
  embedding_model: string;
  similarity: number;
}

export interface KnowledgeSearchResult {
  backend: string;
  embedding_model: string;
  items: KnowledgeMatch[];
}

export interface GatewayStatus {
  gateway_configured: boolean;
  gateway_url: string;
  reachable: boolean;
  llm_model: string;
  embedding_model: string;
  retrieval_backend: string;
}

export interface PolicyMetrics {
  total_cases: number;
  auto_approved: number;
  hitl_review: number;
  auto_resolution_rate: number;
  precision: number;
  recall: number;
  f1: number;
  false_approval_rate: number;
  dollars_at_risk_leaked: number;
  estimated_hours_saved: number;
}

export interface PolicySimulationResult {
  thresholds: {
    price_tolerance_pct: number;
    qty_tolerance_units: number;
    auto_approve_max_usd: number;
    min_auto_confidence: number;
    enforce_contract_caps: boolean;
  };
  baseline: PolicyMetrics;
  simulated: PolicyMetrics;
  deltas: Array<{
    case_id: string;
    invoice_number: string;
    baseline_decision: string;
    simulated_decision: string;
    change_type: 'leaked_exception' | 'newly_auto_approved' | 'newly_flagged' | string;
    exposure_usd: number;
    invoice_total_usd: number;
    baseline_codes: string[];
    simulated_codes: string[];
  }>;
}

export interface OntologyData {
  vendors: Array<{
    id: string;
    canonical_name: string;
    tax_id: string;
    payment_terms_days: number;
    risk_tier: string;
    aliases: Array<{ raw_name: string; source: string; confidence: number }>;
    clauses: Array<{
      id: string;
      clause_type: string;
      sku: string | null;
      max_unit_price: number | null;
      discount_pct: number;
      freight_cap_usd: number | null;
      text_excerpt: string;
      source_doc: string;
    }>;
  }>;
  purchase_orders: Array<{
    po_number: string;
    vendor_id: string;
    total_usd: number;
    issued_at: string;
    source_ref: string;
    lineage: Record<string, unknown>;
    lines: Array<{ sku: string; description: string; quantity: number; unit_price: number }>;
  }>;
  shipments: Array<{
    shipment_number: string;
    po_number: string;
    carrier: string;
    delivered: boolean;
    pod_signed_by: string;
    delivered_at: string;
  }>;
}

export interface EvalRun {
  id: string;
  mode: string;
  total_cases: number;
  exception_precision: number;
  exception_recall: number;
  exception_f1: number;
  false_approval_rate: number;
  code_exact_match_rate: number;
  citation_grounding_rate: number;
  injection_block_rate: number;
  avg_latency_ms: number;
  avg_cost_usd: number;
  estimated_hours_saved: number;
  dollars_protected: number;
  case_results: Array<{
    case_id: string;
    invoice_number: string;
    ground_truth: string;
    predicted: string;
    passed: boolean;
    expected_codes: string[];
    predicted_codes: string[];
    exposure_usd: number;
    confidence: number;
    injection_blocked: boolean;
  }>;
  created_at: string;
}

export interface AuditItem {
  id: string;
  case_id: string | null;
  actor: string;
  actor_role: string;
  action_type: string;
  previous_status: string;
  new_status: string;
  note: string;
  external_ref: string;
  idempotency_key: string;
  rolled_back: boolean;
  created_at: string;
}
