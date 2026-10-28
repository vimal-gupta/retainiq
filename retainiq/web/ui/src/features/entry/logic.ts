// Pure rules of the New entry form: which fields each kind collects, what is required, what the confirm screen shows. No React, no DOM.
import type { EntryKind, PatientRef } from '../../app/AppContext'
import type { OpenEpisode } from './types'

export const FIELDS: Record<EntryKind, string[]> = {
  appointment: ['date', 'time', 'provider_id', 'duration_minutes', 'treatment', 'notes'], followup: ['due_date', 'reason'],
  lead: ['name', 'phone', 'email', 'source', 'interest', 'notes'], patient: ['date_of_birth', 'notes'],
  visit: ['date', 'time', 'treatment', 'revenue', 'notes'], episode: ['treatment', 'notes'],
}
export const LABEL: Record<string, string> = {
  patient_id: 'Patient', date: 'Date', time: 'Time', treatment: 'Treatment', provider_id: 'Provider', duration_minutes: 'Duration', notes: 'Notes', due_date: 'Follow-up date', reason: 'Reason', name: 'Name',
  phone: 'Mobile', email: 'Email', source: 'Source', interest: 'Interested in', date_of_birth: 'Date of birth', revenue: 'Amount (₹)', stage: 'Stage', episode_id: 'Treatment',
}
export const KIND_OPTIONS: [EntryKind, string][] = [
  ['appointment', 'Appointment'], ['followup', 'Follow-up reminder'], ['lead', 'New lead'], ['patient', 'New patient'], ['visit', 'Past visit / walk-in'], ['episode', 'Start a treatment'],
]
export const PICK: EntryKind[] = ['appointment', 'followup', 'visit', 'episode']       // kinds that need an existing (or new) patient
export const EPKINDS: EntryKind[] = ['appointment', 'visit', 'followup']               // kinds that can belong to an open treatment
export const NP_KEYS = ['name', 'phone', 'email', 'preferred_channel', 'consent_granted']
export const COMMIT_KIND: Partial<Record<EntryKind, string>> = { episode: 'episode_start' }   // form type -> server command (the others share their name)
/** Fields that have their own inline error slot; anything else is shown in the general error line. */
export const KNOWN_ERROR_KEYS = new Set(['patient_id', 'episode', 'new_patient.name', 'new_patient.phone', 'new_patient.email', 'new_patient.preferred_channel',
  'date_of_birth', 'new_patient.consent_granted', 'stage', 'source_ep', 'date', 'time', 'provider_id', 'duration_minutes', 'treatment', 'due_date', 'reason', 'name', 'phone', 'email', 'source',
  'interest', 'complete_treatment', 'revenue', 'notes'])

export interface NewPatientForm { name: string; phone: string; email: string; channel: string; consent: boolean }
export interface FormValues { values: Record<string, string>; treatmentId: string; stage: string; epSource: string; last: boolean; np: NewPatientForm }
export interface EntryCtx { patient: PatientRef | null; newMode: boolean; openEps: OpenEpisode[]; epChoice: string | null }
export type Fields = Record<string, unknown>

export const emptyForm = (): FormValues => ({
  values: {}, treatmentId: '', stage: 'enquiry', epSource: 'unknown', last: false,
  np: { name: '', phone: '', email: '', channel: 'whatsapp', consent: false },
})

export function npFields(np: NewPatientForm): Fields {
  const o: Fields = { name: np.name.trim(), phone: np.phone.trim(), preferred_channel: np.channel, consent_granted: np.consent }
  const e = np.email.trim()
  if (e) o.email = e
  return o
}

/** What gets sent to the server for the current form. */
export function collectFields(kind: EntryKind, form: FormValues, ctx: EntryCtx): Fields {
  const f: Fields = {}
  if (kind === 'patient') Object.assign(f, npFields(form.np))
  else if (PICK.includes(kind)) { if (ctx.newMode) f.new_patient = npFields(form.np); else if (ctx.patient) f.patient_id = ctx.patient.patient_id }
  for (const n of FIELDS[kind]) {
    if (n === 'treatment') continue
    const v = (form.values[n] ?? '').trim()
    if (v) f[n] = v
  }
  if (f.duration_minutes) { if (f.provider_id) f.duration_minutes = Number(f.duration_minutes); else delete f.duration_minutes }   // a duration only means something with a provider
  if (FIELDS[kind].includes('treatment') && form.treatmentId) f.treatment_id = Number(form.treatmentId)
  if (EPKINDS.includes(kind) && ctx.patient && ctx.openEps.length) {
    if (ctx.epChoice === 'new') f.new_treatment = true
    else if (ctx.epChoice) { f.episode_id = ctx.epChoice; delete f.treatment_id }
  }
  if (kind === 'episode') { f.stage = form.stage; f.source = form.epSource }
  if (kind === 'visit' && form.last) f.complete_treatment = true
  return f
}

const NEED: Record<EntryKind, string[]> = { appointment: ['date', 'time'], followup: ['due_date', 'reason'], lead: ['name', 'phone'], patient: [], visit: ['date', 'time'], episode: [] }

/** Missing or inconsistent fields as [field, message]. Empty means the form can go to the confirm screen. */
export function validate(kind: EntryKind, f: Fields, ctx: EntryCtx): [string, string][] {
  const errs: [string, string][] = []
  for (const n of NEED[kind]) if (!f[n]) errs.push([n, 'required'])
  if (PICK.includes(kind) && !f.patient_id && !f.new_patient) errs.push(['patient_id', 'choose a patient or add a new one'])
  if (EPKINDS.includes(kind) && ctx.patient && ctx.openEps.length && !ctx.epChoice) errs.push(['episode', 'choose which treatment this is for'])
  const newEpisode = kind === 'episode' || (['appointment', 'visit'].includes(kind) && (ctx.newMode || (ctx.patient && (!ctx.openEps.length || ctx.epChoice === 'new'))))
  if (newEpisode && !f.treatment_id) errs.push(['treatment', 'choose a treatment'])   // every treatment episode has a treatment
  const np = (kind === 'patient' ? f : f.new_patient) as { name?: string; phone?: string } | undefined
  if (np) {
    if (!np.name) errs.push(['new_patient.name', 'required'])
    if (!np.phone) errs.push(['new_patient.phone', 'required'])
  }
  return errs
}

/** The label/value rows of the confirm screen. */
export function summaryRows(kind: EntryKind, kindText: string, f: Fields, ctx: EntryCtx, treatmentName: string, providerName = ''): [string, string][] {
  const rows: [string, string][] = [['Type', kindText]]
  const consent = (v: unknown) => (v ? 'Patient agreed to be contacted' : 'Not recorded')
  for (const [n, v] of Object.entries(f)) {
    if (n === 'patient_id') rows.push(['Patient', ctx.patient?.name ?? ''])
    else if (n === 'new_patient') {
      const p = v as { name: string; phone: string; email?: string; preferred_channel: string; consent_granted: boolean }
      rows.push(['New patient', p.name + ' · ' + p.phone])
      if (p.email) rows.push(['Email', p.email])
      rows.push(['Channel', p.preferred_channel]); rows.push(['Consent', consent(p.consent_granted)])
    } else if (n === 'episode_id') {
      const e = ctx.openEps.find((x) => x.episode_id === v)
      rows.push(['Treatment', (kind === 'followup' ? 'About: ' : 'Add to: ') + (e ? e.title : 'selected treatment')])
    } else if (n === 'complete_treatment') rows.push(['Also', 'Complete the treatment (final visit)'])
    else if (n === 'new_treatment') continue
    else if (n === 'treatment_id') rows.push(['Treatment', treatmentName + (f.new_treatment ? ' — new treatment' : '')])
    else if (n === 'provider_id') rows.push(['Provider', providerName])
    else if (n === 'duration_minutes') rows.push(['Duration', `${v} minutes`])
    else if (n === 'consent_granted') rows.push(['Consent', consent(v)])
    else if (n === 'preferred_channel') rows.push(['Channel', String(v)])
    else rows.push([LABEL[n] || n, String(v)])
  }
  return rows
}

/**
 * Which open treatment a new entry belongs to, so a typed treatment is never silently dropped. Several open treatments on a follow-up, or a
 * different typed treatment, stay undecided (null): the person must choose.
 */
export function deriveEpChoice(kind: EntryKind, openEps: OpenEpisode[], treatmentId: string, treatmentName: string): string | null {
  const typed = treatmentId !== ''
  const match = openEps.find((e) => (e.treatment_id != null ? String(e.treatment_id) === treatmentId : (e.treatment || e.title).toLowerCase() === treatmentName.toLowerCase()))
  if (kind === 'followup') return openEps.length === 1 ? openEps[0].episode_id : null
  return match ? match.episode_id : !typed && openEps.length ? openEps[0].episode_id : null
}

/** Name of an error slot: new-patient fields on the "New patient" form are namespaced. */
export const errorKey = (kind: EntryKind, name: string) => (kind === 'patient' && NP_KEYS.includes(name) ? 'new_patient.' + name : name)
