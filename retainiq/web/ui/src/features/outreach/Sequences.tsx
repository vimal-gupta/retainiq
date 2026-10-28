import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Dialog } from '../../components/Dialog'
import { useToast } from '../../components/Toast'
import { Badge, Card, Empty, Meta, Warn } from '../../components/ui'
import { fmtN } from '../../lib/format'
import { KIND_LABEL, type Sequence, type Template, type TemplateList } from './types'

const DEFAULT_STEPS: Record<string, number[]> = { recall: [0, 14], post_care: [1, 3, 7], review_request: [3], custom: [0] }
interface Draft { id: string | null; name: string; kind: string; trigger: string; months: string; lookback: string; treatments: number[]; skipLow: boolean; steps: { delay: string; template: string }[] }

const blank = (kind = 'recall', templates: Template[] = []): Draft => ({
  id: null, name: '', kind, trigger: kind === 'recall' ? 'lapsed' : 'after_visit', months: '6', lookback: '3', treatments: [], skipLow: false,
  steps: DEFAULT_STEPS[kind].map((d) => ({ delay: String(d), template: templates[0]?.template_id ?? '' })),
})
const fromSeq = (s: Sequence): Draft => ({
  id: s.sequence_id, name: s.name, kind: s.kind, trigger: s.trigger, months: String(s.config.months ?? 6), lookback: String(s.config.lookback_days ?? 3),
  treatments: (s.config.treatment_ids as number[]) ?? [], skipLow: !!s.config.skip_if_low_rating, steps: s.steps.map((x) => ({ delay: String(x.delay_days), template: x.template_id })),
})

function SequenceDialog({ draft, templates, onClose, onSaved }: { draft: Draft | null; templates: Template[]; onClose: () => void; onSaved: () => void }) {
  const { treatments } = useApp()
  const [d, setD] = useState<Draft | null>(draft)
  const [err, setErr] = useState('')
  useEffect(() => { setD(draft); setErr('') }, [draft])
  if (!d) return <Dialog open={false} onClose={onClose}><div /></Dialog>
  const set = (p: Partial<Draft>) => setD({ ...d, ...p })
  const save = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    const lapsed = d.trigger === 'lapsed'
    const config = lapsed ? { months: Number(d.months) } : { lookback_days: Number(d.lookback), treatment_ids: d.treatments, skip_if_low_rating: d.skipLow }
    try {
      await api('/api/outreach/sequences' + (d.id ? '/' + d.id : ''), { body: { name: d.name.trim(), kind: d.kind, trigger: d.kind === 'custom' ? d.trigger : null, config, steps: d.steps.map((s) => ({ delay_days: Number(s.delay), template_id: s.template })) } })
      onSaved()
    } catch (x) { setErr(x instanceof ApiError ? x.fullMessage : 'Something went wrong.') }
  }
  return (
    <Dialog open onClose={onClose} label="Sequence">
      <form onSubmit={save} id="seqform">
        <h2>{d.id ? 'Edit sequence' : 'New sequence'}</h2>
        <label>Name<input id="seq-name" maxLength={80} autoComplete="off" value={d.name} onChange={(e) => set({ name: e.target.value })} /></label>
        {!d.id && <label>Type<select id="seq-kind" value={d.kind} onChange={(e) => setD({ ...blank(e.target.value, templates), name: d.name })}>{Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>}
        {d.kind === 'custom' && <label>Patients join<select id="seq-trigger" value={d.trigger} onChange={(e) => set({ trigger: e.target.value })}><option value="after_visit">After a completed visit</option><option value="lapsed">After a gap in visits</option></select></label>}
        {d.trigger === 'lapsed'
          ? <label>Months without a visit<input id="seq-months" inputMode="numeric" value={d.months} onChange={(e) => set({ months: e.target.value })} /></label>
          : (
            <>
              <label>Days after a visit that still count<input id="seq-lookback" inputMode="numeric" value={d.lookback} onChange={(e) => set({ lookback: e.target.value })} /></label>
              {treatments.length > 0 && <fieldset className="varpick"><legend className="sub2">Only these treatments (none ticked = all)</legend>
                {treatments.map((t) => <label key={t.id} className="check"><input type="checkbox" checked={d.treatments.includes(t.id)} onChange={(e) => set({ treatments: e.target.checked ? [...d.treatments, t.id] : d.treatments.filter((x) => x !== t.id) })} />{t.name}</label>)}</fieldset>}
              {d.kind === 'custom' && <label className="check"><input type="checkbox" checked={d.skipLow} onChange={(e) => set({ skipLow: e.target.checked })} /> Skip patients who rated us low recently</label>}
            </>
          )}
        <b>Steps</b>
        {d.steps.map((s, i) => (
          <div className="row" key={i}>
            <label>Day<input aria-label={`Step ${i + 1} day`} inputMode="numeric" value={s.delay} onChange={(e) => set({ steps: d.steps.map((x, j) => (j === i ? { ...x, delay: e.target.value } : x)) })} /></label>
            <label>Template<select aria-label={`Step ${i + 1} template`} value={s.template} onChange={(e) => set({ steps: d.steps.map((x, j) => (j === i ? { ...x, template: e.target.value } : x)) })}>
              {templates.map((t) => <option key={t.template_id} value={t.template_id}>{t.label}</option>)}</select></label>
          </div>
        ))}
        <div className="actions" style={{ justifyContent: 'flex-start' }}>
          {d.steps.length < 6 && <button type="button" className="ghost sm" onClick={() => set({ steps: [...d.steps, { delay: String(Number(d.steps[d.steps.length - 1]?.delay || 0) + 7), template: templates[0]?.template_id ?? '' }] })}>Add a step</button>}
          {d.steps.length > 1 && <button type="button" className="ghost sm" onClick={() => set({ steps: d.steps.slice(0, -1) })}>Remove last step</button>}
        </div>
        <Meta>Days count from the day the patient joins. Patients who opt out, or who book or come in during a recall, leave the sequence automatically.</Meta>
        <Warn>{err}</Warn>
        <div className="actions"><button type="button" className="ghost" onClick={onClose}>Cancel</button><button type="submit" id="seq-save" disabled={!templates.length}>Save</button></div>
      </form>
    </Dialog>
  )
}

export function Sequences() {
  const { tab } = useApp()
  const { can } = useSession()
  const toast = useToast()
  const manage = can('outreach.manage')
  const [list, setList] = useState<Sequence[] | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [draft, setDraft] = useState<Draft | null>(null)
  const [err, setErr] = useState('')
  const load = useCallback(async () => {
    try { const [s, t] = await Promise.all([api<Sequence[]>('/api/outreach/sequences'), api<TemplateList>('/api/outreach/templates')]); setList(s); setTemplates(t.templates); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [])
  useEffect(() => { if (tab === 'outreach') void load() }, [tab, load])
  const toggle = async (s: Sequence) => { try { await api(`/api/outreach/sequences/${s.sequence_id}/active`, { body: { active: !s.active } }); toast(s.active ? 'Sequence turned off.' : 'Sequence turned on.'); await load() } catch (e) { setErr(e instanceof ApiError ? e.message : 'Something went wrong.') } }

  return (
    <Card title="Sequences">
      <div className="rows" id="seqlist">
        {list?.map((s) => (
          <div className="fu" key={s.sequence_id}>
            <div className="who">
              <b>{s.name}</b> <Badge cls={s.active ? 'completed' : 'unknown'}>{s.active ? 'On' : 'Off'}</Badge>
              <div className="sub2">{KIND_LABEL[s.kind]} · {s.steps.map((x) => `day ${x.delay_days}: ${x.template_label}`).join(' → ')}</div>
              <div className="sub2">{fmtN(s.stats.active_enrolments ?? 0)} in sequence · {fmtN(s.stats.steps_sent ?? 0)} sent · {fmtN(s.stats.steps_due ?? 0)} waiting · {fmtN(s.stats.completed_enrolments ?? 0)} finished · {fmtN(s.stats.stopped_enrolments ?? 0)} left early</div>
            </div>
            {manage && <div className="act"><button type="button" className="ghost" onClick={() => setDraft(fromSeq(s))}>Edit</button><button type="button" className="ghost" onClick={() => void toggle(s)}>{s.active ? 'Turn off' : 'Turn on'}</button></div>}
          </div>
        ))}
      </div>
      {list && !list.length && <Empty>No sequences yet.{manage ? ' Register your templates first, then create a recall, post-care or review sequence.' : ''}</Empty>}
      {manage && <div className="actions" style={{ justifyContent: 'flex-start' }}><button type="button" id="newseq" disabled={!templates.length} onClick={() => setDraft(blank('recall', templates))}>New sequence</button>{!templates.length && <span className="sub2">Register a template first.</span>}</div>}
      <Warn>{err}</Warn>
      <SequenceDialog draft={draft} templates={templates} onClose={() => setDraft(null)} onSaved={() => { setDraft(null); void load() }} />
    </Card>
  )
}
