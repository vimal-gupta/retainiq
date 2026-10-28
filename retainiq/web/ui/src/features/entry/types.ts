import type { EntryKind } from '../../app/AppContext'
import type { PatientPick } from '../../lib/format'

export interface OpenEpisode { episode_id: string; title: string; status: string; started: string; treatment_id?: number | null; treatment?: string | null }

export interface DraftResponse {
  status: string
  warnings: string[]
  tokens: number
  proposal_id: string
  kind: EntryKind
  draft: Record<string, unknown> & { patient?: PatientPick | null; new_patient?: { name: string; phone?: string } | null; treatment_id?: number | null }
  candidates: PatientPick[]
  missing: string[]
}
