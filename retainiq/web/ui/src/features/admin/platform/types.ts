// Shapes of the platform panel endpoints (aggregates and billing only; nothing about any patient).
export type Tier = 'basic' | 'pro' | 'enterprise'
export type DisplayStatus = 'active' | 'trial' | 'at_risk' | 'no_plan' | 'cancelled'
export interface Plan { plan_id: string; name: string; tier: Tier; monthly_price_paise: number; message_limit: number }
export interface Summary {
  active_tenants: number; tenants_basic: number; tenants_pro: number; tenants_enterprise: number; trial_tenants: number; at_risk_tenants: number; no_plan_tenants: number
  mrr_paise: number; arr_paise: number; new_mrr_paise: number; expansion_mrr_paise: number; contraction_mrr_paise: number; churned_mrr_paise: number; net_new_mrr_paise: number
  messages_month: number; messages_prev_month: number
}
export interface Delivery { channel: string; attempted: number; delivered: number; failed: number; delivery_rate: number | null }
export interface Latency { provider: string; probes: number; ok_rate: number | null; p50_ms: number | null; p95_ms: number | null; last_probe_at: string | null; last_ok: number | null }
export interface LlmUsage { month: string; feature: string; requests: number; total_tokens: number; clinics: number }
export interface Classifier { predictions: number; reviewed: number; correct: number; accuracy: number | null }
export interface PlatformOverview { summary: Summary; delivery: Delivery[]; latency: Latency[]; llm: LlmUsage[]; classifier: Classifier; plans: Plan[] }
export interface TenantRow {
  organization_id: string; slug: string; name: string; org_status: string; plan_id: string | null; tier: Tier | null; subscription_status: string | null
  message_limit: number | null; patients_total: number; active_patients: number; messages_month: number; usage_pct: number | null; visits_30d: number
  messages_30d: number; last_login_date: string | null; overdue_invoices: number; health_score: number; health_label: 'healthy' | 'watch' | 'at_risk'; display_status: DisplayStatus
}
export interface FailedPayment { payment_id: string; slug: string; name: string; invoice_id: string; period: string; amount_paise: number; note: string | null; recorded_date: string; next_followup_on: string | null; followup_due: number }
export interface UsageRow { slug: string; name: string; tier: Tier; messages_month: number; message_limit: number; usage_pct: number; level: 'near' | 'over' }
export interface InvoiceRow { invoice_id: string; slug: string; name: string; period: string; amount_paise: number; status: 'open' | 'paid' | 'void'; due_on: string; overdue: boolean }
export interface PlatformBilling { failed_payments: FailedPayment[]; usage: UsageRow[]; invoices: InvoiceRow[] }
