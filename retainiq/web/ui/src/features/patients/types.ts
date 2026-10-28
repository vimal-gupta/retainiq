export interface PatientInfo {
  patient_id: string; name: string | null; age?: number | null; date_of_birth?: string | null; registered: string
  phone?: string | null; email?: string | null; preferred_channel: string; notes?: string | null
}
export interface ConsentEvent { date: string; channel: string; status: string; source: string }
export interface Health {
  lapse_risk_v1: string; value_tier_v1: string; last_visit_date?: string | null; days_since_last_visit?: number | null
  lifetime_revenue_paise?: number | null; has_open_episode: boolean; as_of: string
}
export interface UpcomingVisit { visit_id: string | number; date: string; time?: string | null; treatment?: string | null; title?: string | null }
export interface PastVisit extends UpcomingVisit { status: string; stale?: boolean; revenue_paise?: number | null }
export interface Reminder { reminder_id: string | number; status: string; type: string; title: string; due_date: string; overdue?: boolean; reason?: string | null }
export interface Episode { episode_id: string | number; title: string; status: string; started: string; closed?: string | null; next_follow_up?: string | null }
export interface Profile {
  today: string
  patient: PatientInfo
  consent: { status: string; date?: string | null; source?: string | null; history: ConsentEvent[] }
  health?: Health | null
  upcoming_visits: UpcomingVisit[]
  reminders: Reminder[]
  past_visits: PastVisit[]
  episodes: Episode[]
}
