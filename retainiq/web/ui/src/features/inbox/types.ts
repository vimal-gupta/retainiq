// Shapes of the inbox endpoints. Message text comes from patients and strangers: it is data, rendered as text only.
export interface InboxItem {
  conversation_id: string; channel: string
  party: { kind: 'patient' | 'lead'; id: string; name: string }
  last: { direction: 'inbound' | 'outbound'; kind: string; text: string | null; at: string }
  handler: 'agent' | 'human'; handoff_reason: HandoffReason | null
  needs_reply: boolean; unread: boolean; window_open: boolean; window_until: string | null; consent_status: string | null
  campaign: { name: string; category: 'recall' | 'post_care' | 'review' | 'other' } | null
}
export type HandoffReason = 'opt_out' | 'wants_human' | 'clinical' | 'complaint' | 'unsupported' | 'turn_limit' | 'unavailable' | 'error'
export interface ThreadMessage { message_id: string; direction: 'inbound' | 'outbound'; kind: string; text: string | null; status: string; at: string; error: string | null; by: 'staff' | 'agent' | null; intent: string | null; intent_reviewed: string | null }
export interface Thread {
  conversation_id: string; channel: string; status: 'open' | 'closed'
  party: { kind: 'patient' | 'lead'; id: string; name: string }
  handler: 'agent' | 'human'; handoff_reason: HandoffReason | null
  consent_status: string | null; window_open: boolean; window_until: string | null; messages: ThreadMessage[]
}
