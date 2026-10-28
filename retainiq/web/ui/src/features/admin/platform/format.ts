import { compactR, rupees } from '../../../lib/format'
export const inr = rupees
export const inrCompact = compactR
export const pct = (x: number | null | undefined, digits = 1) => (x == null ? '—' : (x * 100).toFixed(digits) + '%')
export const ms = (x: number | null | undefined) => (x == null ? '—' : Math.round(x) + ' ms')
export const CHANNEL_LABEL: Record<string, string> = { whatsapp: 'WhatsApp', sms: 'SMS', email: 'Email' }
export const PROVIDER_LABEL: Record<string, string> = { whatsapp: 'Meta WhatsApp Business API', sms: 'SMS provider', email: 'Email provider' }
export const FEATURE_LABEL: Record<string, string> = { agent: 'Ask RetainIQ', draft: 'Entry drafting', import_convert: 'Notes to CSV', intent_classifier: 'Intent classifier' }
export const TIER_LABEL: Record<string, string> = { basic: 'Basic', pro: 'Pro', enterprise: 'Enterprise' }
export const STATUS_LABEL: Record<string, string> = { active: 'Active', trial: 'Trial', at_risk: 'At risk', no_plan: 'No plan', cancelled: 'Cancelled' }
/** A probe slower than this at the 95th percentile raises the banner (the provider still works, but slowly). */
export const LATENCY_WARN_MS = 2000
export const thisMonth = () => new Date().toISOString().slice(0, 7)
