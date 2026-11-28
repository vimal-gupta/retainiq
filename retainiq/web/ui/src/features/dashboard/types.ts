// Shapes of GET /api/dashboard (the JSON boundary: validated server-side, read-only here).
export interface Kpis {
  upcoming_7d: number; overdue_followups: number
  // business view only
  patients?: number; in_treatment?: number; high_value_at_risk?: number; high_lapse_open?: number; no_show_rate_90d?: number | null; visits_90d?: number
}
export interface MonthRow { month: string; completed: number; no_show: number; revenue_paise: number }
export interface LapseRow { tier: 'high' | 'medium' | 'low'; low: number; medium: number; high: number }
export interface AttentionRow { patient_id: string; name: string; days_since_last_visit: number; lifetime_revenue_paise: number }
export interface UpcomingRow { patient_id: string; name: string; date: string; time?: string | null; treatment?: string | null }
export interface OverdueRow { reminder_id: string; patient_id: string; name: string; title: string; due_date: string; reason?: string | null }
export interface FollowupItem {
  reminder_id: string; patient_id: string; name: string; title: string; reason?: string | null; due_date: string; days_until: number
  last_sent?: string | null; can_send: boolean; blocked_reason?: string | null; consent_status: string
}
export interface AwaitingItem { visit_id: string; patient_id: string; name: string; date: string; time?: string | null; treatment?: string | null; days_ago: number }
export interface Retention { month: string | null; rate: number | null; previous_rate: number | null; base_patients: number }
export interface Recovered { month: string; paise: number; visits: number; previous_paise: number; series: { month: string; paise: number }[] }
export interface Waiting { count: number; by_channel: Record<string, number>; oldest: { name: string; at: string } | null }
export interface FeedbackItem { patient_id: string; name: string; rating: number | null; nps_score: number | null; date: string; source: string | null; text: string; tags: string[] }
export interface Feedback { window_days: number; responses: number; average_rating: number | null; nps: number | null; nps_responses: number; recent: FeedbackItem[] }
export type SlotStatus = 'booked' | 'partial' | 'cancelled' | 'open'
export interface ScheduleProvider { provider_id: string; name: string; available_minutes: number; booked_minutes: number; fill_rate: number | null; slots: { hour: number; status: SlotStatus }[] }
export interface Schedule { providers: ScheduleProvider[]; fill_rate: number | null; first_hour: number | null; last_hour: number | null }
export interface TodayAppointments { total: number; scheduled: number; completed: number; cancelled: number; no_show: number }
export interface LeadSource { source: string; leads: number; converted: number; seen: number; returned: number }
export interface LeadFunnel { leads: number; converted: number; seen: number; returned: number; by_source: LeadSource[] }
export interface SequenceSummary { sequence_id: string; name: string; kind: string; active: boolean; active_enrolments?: number; steps_sent?: number; steps_due?: number; completed_enrolments?: number; stopped_enrolments?: number; completion_rate?: number | null }
/** Revenue and performance figures: the server sends them only to roles with dashboard.business. */
export interface BusinessData {
  definitions: { lapse_high_days: number }; kpis: Required<Kpis>; retention: Retention; recovered: Recovered; feedback: Feedback; retention_series: { month: string; rate: number | null }[]; lead_funnel: LeadFunnel
  monthly: MonthRow[]; lapse_by_value: LapseRow[]; attention: AttentionRow[]
}
export interface DashboardData extends Partial<Omit<BusinessData, 'kpis'>> {
  as_of: string; today: string; kpis: Kpis; business: boolean
  schedule: Schedule; today_appointments: TodayAppointments; waiting_replies?: number; waiting?: Waiting; sequences?: SequenceSummary[]
  upcoming: UpcomingRow[]; overdue: OverdueRow[]
  followups: { window_days: number; total: number; items: FollowupItem[] }
  awaiting_outcome: { total: number; items: AwaitingItem[] }
}

export const hasBusiness = (d: DashboardData): d is DashboardData & BusinessData => d.business
