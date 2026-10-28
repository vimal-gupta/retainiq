export interface VisitRef { visit_id: string | number; patient_id: string; date: string; time?: string | null; treatment?: string | null; title?: string | null }
export interface FollowItem { reminder_id: string | number; reason?: string | null; title?: string | null; due_date?: string | null }
export type Origin = 'dash' | 'profile'
export interface ReminderPrep { patient_name: string; channel: 'whatsapp' | 'sms' | 'email' | 'phone'; message?: string | null; url?: string; url_prefix?: string }
