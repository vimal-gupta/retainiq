// Shapes of the outreach endpoints. Patient names and the message previews are data: rendered as text only.
export interface QueueItem {
  run_id: string; status: 'due' | 'failed' | 'sending'; due_on: string; patient: { id: string; name: string }; sequence: string; kind: string; step: number
  template: string; message: string; blockers: string[]; note: string | null
}
export interface Queue { items: QueueItem[]; account_ok: boolean }
export interface SeqStats { active_enrolments?: number; completed_enrolments?: number; stopped_enrolments?: number; steps_sent?: number; steps_skipped?: number; steps_due?: number; completion_rate?: number | null }
export interface SeqStep { position: number; delay_days: number; template_id: string; template_label: string }
export interface Sequence { sequence_id: string; name: string; kind: 'recall' | 'post_care' | 'review_request' | 'custom'; trigger: 'lapsed' | 'after_visit'; config: Record<string, unknown>; active: boolean; steps: SeqStep[]; stats: SeqStats }
export interface Template { template_id: string; name: string; language: string; label: string; body_preview: string | null; variables: string[]; active: boolean }
export interface TemplateList { templates: Template[]; review_link: string | null }
export const KIND_LABEL: Record<string, string> = { recall: 'Recall', post_care: 'Post-care check-in', review_request: 'Review request', custom: 'Custom' }
export const VARIABLES: Record<string, string> = {
  patient_first_name: "Patient's first name", clinic_name: 'Clinic name', last_visit_date: 'Date of last visit', review_link: 'Your review link',
}

/** Images arrive as data: URLs; everything is null until the clinic has saved a review link. */
export interface ReviewToolkitData { clinic_name: string; review_url: string | null; invitation: string | null; qr_svg: string | null; qr_png: string | null }
