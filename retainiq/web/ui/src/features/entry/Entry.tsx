import { useEffect, useRef, useState } from 'react'
import { api, ApiError, commit } from '../../api/client'
import { useApp, type EntryKind, type PatientRef } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { pickLabel, uuid, type PatientPick } from '../../lib/format'
import { Field } from '../../components/ui'
import {
  COMMIT_KIND, EPKINDS, FIELDS, KIND_OPTIONS, KNOWN_ERROR_KEYS, LABEL, PICK, collectFields, deriveEpChoice, emptyForm, errorKey, summaryRows, validate,
  type EntryCtx, type FormValues,
} from './logic'
import type { DraftResponse, OpenEpisode } from './types'

const SOURCES = ['google', 'instagram', 'referral', 'walk_in', 'website']
type Step = 'form' | 'confirm' | 'done'
interface Warns { warnings: string[]; newPatient: { name: string; phone?: string } | null; candidates: PatientPick[] }
const noWarns: Warns = { warnings: [], newPatient: null, candidates: [] }

export default function Entry() {
  const { treatments, treatmentLabel, clinicToday, entryRequest, openProfile, providers } = useApp()
  const { can } = useSession()
  const [kind, setKind] = useState<EntryKind>('appointment')
  const [form, setForm] = useState<FormValues>(emptyForm)
  const [patient, setPatientState] = useState<PatientRef | null>(null)
  const [newMode, setNewMode] = useState(false)
  const [psearch, setPsearch] = useState('')
  const [popts, setPopts] = useState<PatientPick[]>([])
  const [openEps, setOpenEps] = useState<OpenEpisode[]>([])
  const [epChoice, setEpChoice] = useState<string | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formerr, setFormerr] = useState('')
  const [existing, setExisting] = useState<string | null>(null)       // patient id the server says already exists (duplicate new patient)
  const [step, setStep] = useState<Step>('form')
  const [rows, setRows] = useState<[string, string][]>([])
  const [origin, setOrigin] = useState<'manual' | 'ai'>('manual')
  const [proposalId, setProposalId] = useState(uuid)
  const [free, setFree] = useState('')
  const [draftMsg, setDraftMsg] = useState(''), [drafting, setDrafting] = useState(false)
  const [warns, setWarns] = useState<Warns>(noWarns)
  const [saving, setSaving] = useState(false)
  const [doneMsg, setDoneMsg] = useState('')
  const [focusNp, setFocusNp] = useState(0)
  const npName = useRef<HTMLInputElement>(null)

  const treatmentId = treatments.some((t) => String(t.id) === form.treatmentId) ? form.treatmentId : ''
  const treatmentName = treatments.find((t) => String(t.id) === treatmentId)?.name ?? ''
  const ctx: EntryCtx = { patient, newMode, openEps, epChoice }
  const live = useRef({ treatmentId, treatmentName }); live.current = { treatmentId, treatmentName }
  const pick = PICK.includes(kind)
  const setVal = (n: string, v: string) => setForm((f) => ({ ...f, values: { ...f.values, [n]: v } }))
  const setNp = (p: Partial<FormValues['np']>) => setForm((f) => ({ ...f, np: { ...f.np, ...p } }))
  const clearErrors = () => { setErrors({}); setFormerr(''); setExisting(null) }

  /** Put each message on its field when the form has a slot for it; everything else goes to the general line. */
  const place = (list: [string, string][]) => {
    const errs: Record<string, string> = {}; let line = ''
    for (const [name, msg] of list) {
      const key = errorKey(kind, name)
      if (KNOWN_ERROR_KEYS.has(key)) errs[key] = msg; else line += `${LABEL[name] || name}: ${msg} `
    }
    return { errs, line }
  }
  const setPatient = (p: PatientRef | null) => { setPatientState(p); if (p) setNewMode(false); setPopts([]); setPsearch('') }

  // Search while typing (250 ms after the last key).
  useEffect(() => {
    const v = psearch.trim()
    if (v.length < 2) { setPopts([]); return }
    let alive = true
    const t = setTimeout(() => { api<PatientPick[]>('/api/patients?q=' + encodeURIComponent(v)).then((r) => alive && setPopts(r)).catch(() => alive && setPopts([])) }, 250)
    return () => { alive = false; clearTimeout(t) }
  }, [psearch])

  // Which open treatment is this for? Fetched whenever the patient or kind changes.
  const pid = patient?.patient_id
  useEffect(() => {
    setOpenEps([]); setEpChoice(null)
    if (!pid || !EPKINDS.includes(kind)) return
    let alive = true
    api<OpenEpisode[]>('/api/patients/' + encodeURIComponent(pid) + '/episodes').then((eps) => {
      if (!alive) return
      setOpenEps(eps); setEpChoice(deriveEpChoice(kind, eps, live.current.treatmentId, live.current.treatmentName))
    }).catch(() => {})
    return () => { alive = false }
  }, [pid, kind])

  useEffect(() => { if (focusNp) npName.current?.focus() }, [focusNp])

  const startNew = (name?: string, phone?: string) => {
    setPatientState(null); setNewMode(true)
    if (name) setNp({ name }); if (phone) setNp({ phone })
    setFocusNp((n) => n + 1)
  }

  const resetForm = () => {
    setProposalId(uuid()); setOrigin('manual'); setNewMode(false); setForm(emptyForm()); setPatient(null); setFree(''); setWarns(noWarns); setDraftMsg(''); clearErrors()
  }

  // "Book appointment" etc. from a profile: start clean, with the kind and patient chosen.
  const handled = useRef(0)
  useEffect(() => {
    if (!entryRequest || entryRequest.nonce === handled.current) return
    handled.current = entryRequest.nonce
    resetForm(); setStep('form'); setKind(entryRequest.kind); setPatient(entryRequest.patient)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entryRequest])

  const changeKind = (k: EntryKind) => { setNewMode(false); setPatient(null); setKind(k); clearErrors() }

  const draft = async () => {
    const text = free.trim()
    if (!text) return
    setDrafting(true); setDraftMsg('Drafting…'); setWarns(noWarns)
    try {
      const j = await api<DraftResponse>('/api/draft', { body: { question: text } })
      setDraftMsg(j.status === 'unsupported' ? '' : `${j.tokens} tokens`)
      if (j.status === 'unsupported') { setWarns({ ...noWarns, warnings: j.warnings }); return }
      setProposalId(j.proposal_id); setOrigin('ai')
      const k = j.kind, d = j.draft
      setKind(k); setNewMode(false); setPatient(d.patient ? { patient_id: d.patient.patient_id, name: d.patient.name } : null)
      setForm((f) => {
        const values = { ...f.values }
        for (const n of FIELDS[k]) if (n !== 'treatment') values[n] = String(d[n] ?? '')
        return { ...f, values, treatmentId: FIELDS[k].includes('treatment') ? (d.treatment_id != null ? String(d.treatment_id) : '') : f.treatmentId }
      })
      setWarns({ warnings: j.warnings, newPatient: d.new_patient ?? null, candidates: j.candidates })
      const miss = j.missing.map((m): [string, string] => [m === 'patient' ? 'patient_id' : m, 'needed'])
      const kk = (n: string) => (k === 'patient' && ['name', 'phone', 'email', 'preferred_channel', 'consent_granted'].includes(n) ? 'new_patient.' + n : n)
      const errs: Record<string, string> = {}; let line = ''
      for (const [n, m] of miss) { if (KNOWN_ERROR_KEYS.has(kk(n))) errs[kk(n)] = m; else line += `${LABEL[n] || n}: ${m} ` }
      setErrors(errs); setFormerr(line); setExisting(null)
    } catch (x) { setDraftMsg((x as Error).message) } finally { setDrafting(false) }
  }

  const review = () => {
    clearErrors()
    const f = collectFields(kind, form, ctx)
    const bad = validate(kind, f, ctx)
    if (bad.length) { const { errs, line } = place(bad); setErrors(errs); setFormerr(line); return }
    setRows(summaryRows(kind, KIND_OPTIONS.find(([k]) => k === kind)![1], f, ctx, treatmentName,
      providers.find((p) => p.provider_id === f.provider_id)?.display_name ?? ''))
    setStep('confirm')
  }

  const save = async () => {
    setSaving(true)
    try {
      const j = await commit(COMMIT_KIND[kind] || kind, collectFields(kind, form, ctx), proposalId)
      setDoneMsg('✓ ' + j.summary + (j.already_committed ? ' (already saved earlier)' : '') + '  ref ' + j.entity_id.slice(0, 8)); setStep('done')
    } catch (x) {
      setStep('form'); clearErrors()
      if (x instanceof ApiError && x.status !== 0) {
        const { errs, line } = place(Object.entries(x.fieldErrors))
        setErrors(errs); setFormerr(x.message + ' ' + line)
        const dp = (x.detail as { patient_id?: string } | null)?.patient_id
        if (dp && newMode) setExisting(dp)
      } else setFormerr('Network error. Nothing was lost: saving again is safe.')
    } finally { setSaving(false) }
  }

  const hideTreatment = !!(patient && openEps.length && epChoice && epChoice !== 'new')   // the treatment comes from the chosen episode
  const showEps = EPKINDS.includes(kind) && !!patient && openEps.length > 0
  const showNp = kind === 'patient' || (pick && newMode)
  const err = (k: string) => errors[k]
  const canManage = can('treatment.manage')

  return (
    <div className="scrollpanel" id="entry">
      <div className="wrap">
        <div className="card">
          <h2>Describe it (optional)</h2>
          <textarea id="free" rows={3} maxLength={500} placeholder="e.g. Book Arjun Menon next Tuesday 4pm for a filling" value={free} onChange={(e) => setFree(e.target.value)} />
          <div className="actions">
            <span id="draftmsg" className="meta" style={{ margin: '0 auto 0 0' }}>{draftMsg}</span>
            <button id="draftbtn" className="ghost" disabled={drafting} onClick={draft}>Draft with AI</button>
          </div>
          <div id="warns">
            {warns.warnings.map((w, i) => <div key={i} className="warn">⚠ {w}</div>)}
            {warns.newPatient && (
              <button type="button" className="ghost" onClick={() => { startNew(warns.newPatient!.name, warns.newPatient!.phone); setWarns((w) => ({ ...w, newPatient: null })) }}>
                Register "{warns.newPatient.name}" as a new patient
              </button>
            )}
            {warns.candidates.length > 0 && (
              <div className="opts">
                {warns.candidates.map((c) => (
                  <button key={c.patient_id} type="button" onClick={() => { setPatient({ patient_id: c.patient_id, name: c.name }); setWarns((w) => ({ ...w, candidates: [] })) }}>{pickLabel(c)}</button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="card" id="form" hidden={step !== 'form'}>
          <h2>Entry</h2>
          <label>Type
            <select id="kind" value={kind} onChange={(e) => changeKind(e.target.value as EntryKind)}>
              {KIND_OPTIONS.map(([k, t]) => <option key={k} value={k} hidden={k === 'episode' && !canManage} disabled={k === 'episode' && !canManage}>{t}</option>)}
            </select>
          </label>

          {pick && (
            <div id="patientbox" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              {!patient && !newMode && (
                <>
                  <Field label="Patient" error={err('patient_id')}>
                    <input id="psearch" placeholder="Search by name…" autoComplete="off" value={psearch} onChange={(e) => setPsearch(e.target.value)} />
                  </Field>
                  <div id="popts" className="opts">
                    {popts.map((p) => <button key={p.patient_id} type="button" onClick={() => setPatient({ patient_id: p.patient_id, name: p.name })}>{pickLabel(p)}</button>)}
                  </div>
                  <button className="ghost" id="pnew" type="button" onClick={() => startNew(psearch.trim())}>+ New patient</button>
                </>
              )}
              {patient && (
                <div id="pchip" className="chip">
                  <span id="pname">{patient.name}</span>
                  <span>
                    <button className="ghost" id="pprof" type="button" onClick={() => openProfile(patient.patient_id)}>Profile</button>{' '}
                    <button className="ghost" id="pclear" type="button" onClick={() => setPatient(null)}>Change</button>
                  </span>
                </div>
              )}
              {pick && newMode && <button className="ghost" id="pback" type="button" onClick={() => setNewMode(false)}>Search existing patients instead</button>}
              {!patient && newMode && err('patient_id') && <small className="err">{err('patient_id')}</small>}
            </div>
          )}

          {showEps && (
            <div id="epbox" className="sub">
              <Field label="Which treatment is this for?" error={err('episode')}>
                <span />
              </Field>
              <div id="epopts" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {openEps.map((e) => (
                  <label key={e.episode_id} className="check">
                    <input type="radio" name="ep" value={e.episode_id} checked={epChoice === e.episode_id} onChange={() => { setEpChoice(e.episode_id); setErrors((x) => ({ ...x, episode: '' })) }} />
                    {`${kind === 'followup' ? 'About' : 'Add to'}: ${e.title} (${e.status}, since ${e.started})`}
                  </label>
                ))}
                {kind !== 'followup' && (
                  <label className="check">
                    <input type="radio" name="ep" value="new" checked={epChoice === 'new'} onChange={() => { setEpChoice('new'); setErrors((x) => ({ ...x, episode: '' })) }} />
                    Start a new treatment
                  </label>
                )}
              </div>
            </div>
          )}

          {showNp && (
            <div id="npbox" className="sub">
              <div className="row">
                <Field label="Full name" error={err('new_patient.name')}>
                  <input id="np-name" ref={npName} maxLength={100} autoComplete="off" value={form.np.name} onChange={(e) => setNp({ name: e.target.value })} />
                </Field>
                <Field label="Mobile" error={err('new_patient.phone')}>
                  <input id="np-phone" inputMode="tel" placeholder="98765 43210" value={form.np.phone} onChange={(e) => setNp({ phone: e.target.value })} />
                </Field>
              </div>
              <div className="row">
                <Field label="Email (optional)" error={err('new_patient.email')}>
                  <input id="np-email" maxLength={120} value={form.np.email} onChange={(e) => setNp({ email: e.target.value })} />
                </Field>
                <Field label="Preferred channel" error={err('new_patient.preferred_channel')}>
                  <select id="np-channel" value={form.np.channel} onChange={(e) => setNp({ channel: e.target.value })}>
                    {['whatsapp', 'sms', 'email', 'phone', 'none'].map((c) => <option key={c}>{c}</option>)}
                  </select>
                </Field>
              </div>
              {kind === 'patient' && (
                <Field label="Date of birth (optional)" error={err('date_of_birth')}>
                  <input type="date" id="f-date_of_birth" value={form.values.date_of_birth ?? ''} onChange={(e) => setVal('date_of_birth', e.target.value)} />
                </Field>
              )}
              <label className={'check' + (err('new_patient.consent_granted') ? ' bad' : '')}>
                <input type="checkbox" id="np-consent" checked={form.np.consent} onChange={(e) => setNp({ consent: e.target.checked })} /> The patient agreed to be contacted (reminders, offers)
              </label>
            </div>
          )}

          {kind === 'episode' && (
            <div className="row">
              <Field label="Stage" error={err('stage')}>
                <select id="f-stage" value={form.stage} onChange={(e) => setForm((f) => ({ ...f, stage: e.target.value }))}>
                  <option value="enquiry">Enquiry (not booked yet)</option><option value="contacted">Contacted</option><option value="booked">Booked</option><option value="active">Active (treatment under way)</option>
                </select>
              </Field>
              <Field label="How did they find us?" error={err('source_ep')}>
                <select id="f-ep_source" value={form.epSource} onChange={(e) => setForm((f) => ({ ...f, epSource: e.target.value }))}>
                  <option value="unknown">Unknown</option>{SOURCES.map((s) => <option key={s}>{s}</option>)}
                </select>
              </Field>
            </div>
          )}
          {(kind === 'appointment' || kind === 'visit') && (
            <div className="row">
              <Field label="Date" error={err('date')}>
                <input type="date" id="f-date" max={kind === 'visit' && clinicToday ? clinicToday : undefined} value={form.values.date ?? ''} onChange={(e) => setVal('date', e.target.value)} />
              </Field>
              <Field label="Time" error={err('time')}>
                <input type="time" id="f-time" value={form.values.time ?? ''} onChange={(e) => setVal('time', e.target.value)} />
              </Field>
            </div>
          )}
          {kind === 'appointment' && providers.length > 0 && (
            <div className="row">
              <Field label="Provider (optional)" error={err('provider_id')}>
                <select id="f-provider_id" value={form.values.provider_id ?? ''} onChange={(e) => setVal('provider_id', e.target.value)}>
                  <option value="">No provider</option>
                  {providers.map((p) => <option key={p.provider_id} value={p.provider_id}>{p.display_name}</option>)}
                </select>
              </Field>
              <Field label="Length" error={err('duration_minutes')}>
                <select id="f-duration_minutes" value={form.values.duration_minutes ?? ''} disabled={!form.values.provider_id} onChange={(e) => setVal('duration_minutes', e.target.value)}>
                  <option value="">Default (30 minutes)</option>
                  {[15, 45, 60, 90, 120].map((m) => <option key={m} value={String(m)}>{m} minutes</option>)}
                </select>
              </Field>
            </div>
          )}
          {FIELDS[kind].includes('treatment') && !hideTreatment && (
            <Field label={<span id="tlabel">{'Treatment' + (treatmentLabel ? ' — ' + treatmentLabel + ' clinic' : '')}</span>} error={err('treatment')}>
              <select id="f-treatment" value={treatmentId} onChange={(e) => setForm((f) => ({ ...f, treatmentId: e.target.value }))}>
                <option value="">Choose a treatment…</option>
                {treatments.map((t) => <option key={t.id} value={String(t.id)}>{t.name}</option>)}
              </select>
            </Field>
          )}

          {kind === 'followup' && (
            <>
              <div className="row">
                <Field label="Follow-up date" error={err('due_date')}><input type="date" id="f-due_date" value={form.values.due_date ?? ''} onChange={(e) => setVal('due_date', e.target.value)} /></Field>
                <span />
              </div>
              <Field label="Reason" error={err('reason')}><input id="f-reason" maxLength={200} value={form.values.reason ?? ''} onChange={(e) => setVal('reason', e.target.value)} /></Field>
            </>
          )}

          {kind === 'lead' && (
            <>
              <div className="row">
                <Field label="Name" error={err('name')}><input id="f-name" maxLength={100} value={form.values.name ?? ''} onChange={(e) => setVal('name', e.target.value)} /></Field>
                <Field label="Mobile" error={err('phone')}><input id="f-phone" inputMode="tel" placeholder="98765 43210" value={form.values.phone ?? ''} onChange={(e) => setVal('phone', e.target.value)} /></Field>
              </div>
              <div className="row">
                <Field label="Email (optional)" error={err('email')}><input id="f-email" maxLength={120} value={form.values.email ?? ''} onChange={(e) => setVal('email', e.target.value)} /></Field>
                <Field label="Source" error={err('source')}>
                  <select id="f-source" value={form.values.source ?? ''} onChange={(e) => setVal('source', e.target.value)}>
                    <option value="">Unknown</option>{SOURCES.map((s) => <option key={s}>{s}</option>)}
                  </select>
                </Field>
              </div>
              <Field label="Interested in (optional)" error={err('interest')}><input id="f-interest" maxLength={80} value={form.values.interest ?? ''} onChange={(e) => setVal('interest', e.target.value)} /></Field>
            </>
          )}

          {kind === 'visit' && (
            <>
              {canManage && (
                <label className={'check' + (err('complete_treatment') ? ' bad' : '')}>
                  <input type="checkbox" id="f-last" checked={form.last} onChange={(e) => setForm((f) => ({ ...f, last: e.target.checked }))} /> This was the final visit: also mark the treatment as completed
                </label>
              )}
              <Field label="Amount charged, ₹ (optional)" error={err('revenue')}>
                <input id="f-revenue" inputMode="decimal" placeholder="e.g. 1500" autoComplete="off" value={form.values.revenue ?? ''} onChange={(e) => setVal('revenue', e.target.value)} />
              </Field>
            </>
          )}
          {kind !== 'followup' && (
            <Field label="Notes (optional)" error={err('notes')}><input id="f-notes" maxLength={500} value={form.values.notes ?? ''} onChange={(e) => setVal('notes', e.target.value)} /></Field>
          )}

          <div id="formerr" className="warn">{formerr}</div>
          {existing && (
            <button type="button" className="ghost" id="usex" onClick={() => { setPatient({ patient_id: existing, name: form.np.name.trim() }); clearErrors() }}>Use the existing patient</button>
          )}
          <div className="actions">
            <button className="ghost" id="reset" type="button" onClick={resetForm}>Clear</button>
            <button id="review" type="button" onClick={review}>Review</button>
          </div>
        </div>

        <div className="card" id="confirm" hidden={step !== 'confirm'}>
          <h2>Confirm</h2>
          <dl id="summary">{rows.flatMap(([a, v], i) => [<dt key={'t' + i}>{a}</dt>, <dd key={'d' + i}>{v}</dd>])}</dl>
          <div className="meta" id="origin">{origin === 'ai' ? 'Drafted by AI from your text. Check every field before saving.' : 'Entered manually.'}</div>
          <div className="actions">
            <button className="ghost" id="back" type="button" onClick={() => setStep('form')}>Back</button>
            <button id="save" type="button" disabled={saving} onClick={save}>Confirm &amp; save</button>
          </div>
        </div>
        <div className="card" id="done" hidden={step !== 'done'}>
          <div id="donemsg" className="ok">{doneMsg}</div>
          <div className="actions"><button id="another" type="button" onClick={() => { setStep('form'); resetForm() }}>Add another</button></div>
        </div>
      </div>
    </div>
  )
}
