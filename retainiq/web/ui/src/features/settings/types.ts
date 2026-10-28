export interface TreatmentRow { id: number; name: string; active: boolean; source?: string }
export interface TreatmentList { label: string; treatments: TreatmentRow[] }
export interface TeamUser {
  user_id: string; name: string; email: string; role: string; status: string; you?: boolean
  must_change_password?: boolean; last_login_at?: string | null
}
export interface TeamAddResult { temp_password?: string | null }
export interface ImportBatch {
  batch_id: string; created_at: string; counts: { patients: number; treatments: number; visits: number }
  by: string; files: string[]; status: string; undone_at?: string | null; can_undo: boolean; blockers: Record<string, number>
}
export interface ImportReport {
  summary: Record<string, number | string | null>
  new_treatments: string[]
  problem_counts: { error: number; warning: number }
  problems: { severity: string; file: string; line?: number | null; field?: string | null; message: string }[]
  problems_truncated?: number
  unknown_treatments: Record<string, number>
  nothing_new?: boolean
  can_commit: boolean
  hash: string
}
export interface ConvertResult {
  csvs: Record<'patients' | 'treatments' | 'visits', string>
  counts: { patients: number; treatments: number; visits: number }
  warnings: string[]
}
