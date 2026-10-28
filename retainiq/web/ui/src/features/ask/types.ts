import type { PatientPick } from '../../lib/format'

export interface AskResponse {
  answer: string; steps: number; tokens: number; request_id: string
  patients?: PatientPick[]
  queries: { sql: string; ok: boolean; rows?: number; refusal?: string }[]
}
export interface AskMessage { id: number; text: string; user?: boolean; error?: boolean; result?: AskResponse }
