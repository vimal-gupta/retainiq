// Shapes of the inbox endpoints. Message text comes from patients and strangers: it is data, rendered as text only.
export interface InboxItem {
  conversation_id: string; channel: string
  party: { kind: 'patient' | 'lead'; id: string; name: string }
  last: { direction: 'inbound' | 'outbound'; kind: string; text: string | null; at: string }
  needs_reply: boolean; unread: boolean; window_open: boolean; window_until: string | null; consent_status: string | null
  campaign: { name: string; category: 'recall' | 'post_care' | 'review' | 'other' } | null
}
export interface ThreadMessage { message_id: string; direction: 'inbound' | 'outbound'; kind: string; text: string | null; status: string; at: string; error: string | null }
export interface Thread {
  conversation_id: string; channel: string; status: 'open' | 'closed'
  party: { kind: 'patient' | 'lead'; id: string; name: string }
  consent_status: string | null; window_open: boolean; window_until: string | null; messages: ThreadMessage[]
}
