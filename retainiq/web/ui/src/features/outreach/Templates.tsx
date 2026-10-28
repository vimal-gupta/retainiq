import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, ApiError } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { useToast } from '../../components/Toast'
import { Card, Empty, Meta, Warn } from '../../components/ui'
import { VARIABLES, type TemplateList } from './types'

/** The WhatsApp templates the clinic created and got approved in Meta. RetainIQ sends them by name; it never edits or submits them. */
export function Templates() {
  const { tab } = useApp()
  const { can } = useSession()
  const toast = useToast()
  const manage = can('outreach.manage')
  const [data, setData] = useState<TemplateList | null>(null)
  const [err, setErr] = useState('')
  const [name, setName] = useState(''), [label, setLabel] = useState(''), [lang, setLang] = useState('en'), [preview, setPreview] = useState(''), [vars, setVars] = useState<string[]>([])
  const [link, setLink] = useState('')

  const load = useCallback(async () => {
    try { const d = await api<TemplateList>('/api/outreach/templates' + (manage ? '?all=true' : '')); setData(d); setLink(d.review_link ?? ''); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [manage])
  useEffect(() => { if (tab === 'outreach') void load() }, [tab, load])
  const fail = (e: unknown) => setErr(e instanceof ApiError ? e.fullMessage : 'Something went wrong.')

  const add = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    try { await api('/api/outreach/templates', { body: { name: name.trim(), language: lang.trim(), label: label.trim(), body_preview: preview.trim() || null, variables: vars } }); toast('Template added.'); setName(''); setLabel(''); setPreview(''); setVars([]); await load() }
    catch (x) { fail(x) }
  }
  const setActive = async (id: string, active: boolean) => { try { await api(`/api/outreach/templates/${id}/active`, { body: { active } }); await load() } catch (x) { fail(x) } }
  const saveLink = async () => { try { await api('/api/outreach/review-link', { body: { url: link.trim() || null } }); toast('Review link saved.'); await load() } catch (x) { fail(x) } }

  return (
    <>
      <Card title="Approved templates">
        <div className="rows" id="templatelist">
          {data?.templates.map((t) => (
            <div className="fu" key={t.template_id}>
              <div className="who"><b>{t.label}</b>{!t.active && <> <span className="sub2">(retired)</span></>}
                <div className="sub2">{t.name} · {t.language}{t.variables.length ? ` · fills in: ${t.variables.map((v) => VARIABLES[v] ?? v).join(', ')}` : ''}</div>
                {t.body_preview && <div className="qmsg">{t.body_preview}</div>}</div>
              {manage && <div className="act"><button type="button" className="ghost" onClick={() => void setActive(t.template_id, !t.active)}>{t.active ? 'Retire' : 'Restore'}</button></div>}
            </div>
          ))}
        </div>
        {data && !data.templates.length && <Empty>No templates yet. Create and approve them in your Meta WhatsApp Manager, then register them here by name.</Empty>}
        <Warn>{err}</Warn>
      </Card>
      {manage && (
        <Card title="Register a template">
          <form onSubmit={add} id="tplform" className="sub">
            <div className="row">
              <label>Template name in Meta<input id="tpl-name" maxLength={200} autoComplete="off" placeholder="recall_6_months" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} /></label>
              <label>Language code<input id="tpl-lang" maxLength={10} autoComplete="off" value={lang} onChange={(e) => setLang(e.target.value)} /></label>
            </div>
            <label>What staff see (a short name)<input id="tpl-label" maxLength={80} autoComplete="off" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Six-month recall" /></label>
            <label>Message text, for the preview (optional)<textarea id="tpl-preview" rows={3} maxLength={1000} value={preview} onChange={(e) => setPreview(e.target.value)} placeholder="Hi {{1}}, it has been a while since your visit to {{2}}." /></label>
            <fieldset className="varpick"><legend className="sub2">Fills {'{{1}}'}, {'{{2}}'}… in this order</legend>
              {Object.entries(VARIABLES).map(([k, text]) => (
                <label key={k} className="check"><input type="checkbox" checked={vars.includes(k)} onChange={(e) => setVars((v) => (e.target.checked ? [...v, k] : v.filter((x) => x !== k)))} />{text}{vars.includes(k) ? <span className="sub2"> → {'{{'}{vars.indexOf(k) + 1}{'}}'}</span> : null}</label>
              ))}
            </fieldset>
            <div className="actions"><button id="tpl-add" type="submit" disabled={!name.trim() || label.trim().length < 2}>Register template</button></div>
          </form>
          <Meta>Values are filled in the order you tick them. The message text here is only a preview for staff; Meta sends the approved wording.</Meta>
        </Card>
      )}
      {manage && (
        <Card title="Google review link">
          <div className="row">
            <label>Link patients are sent for reviews<input id="reviewlink" maxLength={300} autoComplete="off" placeholder="https://g.page/r/…" value={link} onChange={(e) => setLink(e.target.value)} /></label>
            <span style={{ alignSelf: 'end' }}><button id="savelink" type="button" onClick={() => void saveLink()}>Save link</button></span>
          </div>
        </Card>
      )}
    </>
  )
}
