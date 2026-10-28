import { describe, expect, it } from 'vitest'
import { collectFields, deriveEpChoice, emptyForm, errorKey, summaryRows, validate, type EntryCtx } from './logic'

const eps = [{ episode_id: 'e1', title: 'Root canal', status: 'active', started: '2026-09-01', treatment_id: 5 }]
const none: EntryCtx = { patient: null, newMode: false, openEps: [], epChoice: null }
const withPatient: EntryCtx = { patient: { patient_id: 'p1', name: 'Asha' }, newMode: false, openEps: [], epChoice: null }

describe('collectFields', () => {
  it('sends trimmed non-empty fields, the patient id and the treatment id', () => {
    const form = emptyForm(); form.values = { date: ' 2026-10-01 ', time: '10:00', notes: '  ' }; form.treatmentId = '7'
    expect(collectFields('appointment', form, withPatient)).toEqual({ patient_id: 'p1', date: '2026-10-01', time: '10:00', treatment_id: 7 })
  })
  it('a chosen open treatment replaces the treatment id; "new" asks for a new treatment', () => {
    const form = emptyForm(); form.treatmentId = '7'
    expect(collectFields('visit', form, { ...withPatient, openEps: eps, epChoice: 'e1' })).toMatchObject({ episode_id: 'e1' })
    expect(collectFields('visit', form, { ...withPatient, openEps: eps, epChoice: 'e1' })).not.toHaveProperty('treatment_id')
    expect(collectFields('visit', form, { ...withPatient, openEps: eps, epChoice: 'new' })).toMatchObject({ new_treatment: true, treatment_id: 7 })
  })
  it('a new patient carries consent only when ticked; episode adds stage and source; visit adds the final-visit flag', () => {
    const form = emptyForm(); form.np = { name: ' Ravi ', phone: '98765', email: '', channel: 'sms', consent: false }; form.last = true
    expect(collectFields('patient', form, none)).toEqual({ name: 'Ravi', phone: '98765', preferred_channel: 'sms', consent_granted: false })
    expect(collectFields('episode', form, { ...none, newMode: true })).toMatchObject({ new_patient: { name: 'Ravi' }, stage: 'enquiry', source: 'unknown' })
    expect(collectFields('visit', form, withPatient)).toMatchObject({ complete_treatment: true })
  })
})

describe('validate', () => {
  it('requires the kind-specific fields and a patient', () => {
    const errs = validate('appointment', collectFields('appointment', emptyForm(), none), none)
    expect(errs).toEqual(expect.arrayContaining([['date', 'required'], ['time', 'required'], ['patient_id', 'choose a patient or add a new one']]))
  })
  it('asks which treatment when several are open, and for a treatment when starting a new one', () => {
    const ctx = { ...withPatient, openEps: eps }
    expect(validate('followup', { patient_id: 'p1', due_date: 'x', reason: 'y' }, ctx)).toEqual([['episode', 'choose which treatment this is for']])
    expect(validate('episode', { patient_id: 'p1' }, withPatient)).toEqual([['treatment', 'choose a treatment']])
  })
  it('a new patient needs name and mobile', () => {
    expect(validate('patient', { name: '', phone: '' }, none)).toEqual([['new_patient.name', 'required'], ['new_patient.phone', 'required']])
  })
})

describe('summaryRows and deriveEpChoice', () => {
  it('lists patient, treatment and notes for the confirm screen', () => {
    const rows = summaryRows('appointment', 'Appointment', { patient_id: 'p1', date: '2026-10-01', treatment_id: 7, notes: 'n' }, withPatient, 'Filling')
    expect(rows).toEqual([['Type', 'Appointment'], ['Patient', 'Asha'], ['Date', '2026-10-01'], ['Treatment', 'Filling'], ['Notes', 'n']])
  })
  it('picks the matching open treatment, the only one for a follow-up, or leaves a different typed treatment undecided', () => {
    expect(deriveEpChoice('visit', eps, '5', 'Root canal')).toBe('e1')
    expect(deriveEpChoice('visit', eps, '', '')).toBe('e1')
    expect(deriveEpChoice('visit', eps, '9', 'Filling')).toBeNull()
    expect(deriveEpChoice('followup', [...eps, { ...eps[0], episode_id: 'e2' }], '', '')).toBeNull()
  })
  it('namespaces new-patient errors only on the New patient form', () => {
    expect(errorKey('patient', 'name')).toBe('new_patient.name')
    expect(errorKey('lead', 'name')).toBe('name')
  })
})
