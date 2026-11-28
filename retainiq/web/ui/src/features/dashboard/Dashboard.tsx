import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { api } from '../../api/client'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Badge } from '../../components/ui'
import { compactR, dayDiff, dowDate, fmtN, rupees } from '../../lib/format'
import { DoneButton, OutcomeButton, ReminderButton } from '../actions'
import { ColChart, Figure, RISK, StackChart, TIER_LABEL } from './charts'
import { Overview } from './Overview'
import { hasBusiness, type BusinessData, type DashboardData } from './types'

const Tile = ({ label, value, sub, hero }: { label: string; value: string; sub: string; hero?: boolean }) => (
  <div className={'tile' + (hero ? ' hero' : '')}><div className="l">{label}</div><div className="v">{value}</div><div className="s">{sub}</div></div>
)

function Card({ title, caption, children }: { title: string; caption?: string; children: ReactNode }) {
  return (
    <section className="fig">
      <header><h2>{title}</h2></header>
      {caption != null && <div className="cap">{caption}</div>}
      {children}
    </section>
  )
}

const Who = ({ name, id, sub }: { name: string; id: string; sub: string }) => {
  const { openProfile } = useApp()
  return <div className="who"><button className="lk" type="button" onClick={() => openProfile(id)}>{name}</button><div className="sub2">{sub}</div></div>
}

function ListCard<T extends { patient_id: string }>({ title, caption, items, row, empty }: {
  title: string; caption?: string; items: T[]; row: (i: T) => [string, string]; empty: string
}) {
  const { openProfile } = useApp()
  return (
    <Card title={title} caption={caption}>
      <div className="rows">
        {!items.length && <div className="empty">{empty}</div>}
        {items.map((i, k) => {
          const [l, r] = row(i)
          return <button key={k} type="button" className="row" onClick={() => openProfile(i.patient_id)}><span className="n">{l}</span><span className="r">{r}</span></button>
        })}
      </div>
    </Card>
  )
}

/** Headline patient figures: value, lapse risk and no-shows. Business view only. */
function BusinessKpis({ d }: { d: DashboardData & BusinessData }) {
  const k = d.kpis
  const hv = d.lapse_by_value.find((r) => r.tier === 'high')!, hvAll = hv.low + hv.medium + hv.high
  return (
    <div className="kpis">
        <Tile hero label="High-value patients at risk" value={fmtN(k.high_value_at_risk)} sub={`of ${fmtN(hvAll)} high-value patients · high lapse risk, still in treatment`} />
        <Tile label="In treatment" value={fmtN(k.in_treatment)} sub={`of ${fmtN(k.patients)} patient records`} />
        <Tile label="High lapse risk" value={fmtN(k.high_lapse_open)} sub={`in treatment, over ${d.definitions.lapse_high_days} days since last visit`} />
        <Tile label="Upcoming, next 7 days" value={fmtN(k.upcoming_7d)} sub="scheduled appointments" />
        <Tile label="Overdue follow-ups" value={fmtN(k.overdue_followups)} sub="pending and past their due date" />
        <Tile label="No-show rate" value={k.no_show_rate_90d == null ? '—' : (k.no_show_rate_90d * 100).toFixed(1) + '%'} sub={`last 90 days · ${fmtN(k.visits_90d)} visits`} />
    </div>
  )
}

/** Visits, revenue and value-by-lapse charts. Business view only. */
function BusinessCharts({ d, range }: { d: DashboardData & BusinessData; range: number }) {
  const months = d.monthly.slice(-range)
  const stackRows = d.lapse_by_value.map((r) => ({ ...r, total: r.low + r.medium + r.high }))
  return (
      <div className="charts">
        <Figure title="Completed visits per month" caption="Full calendar months before this one"
          table={{ cols: ['Month', 'Completed visits', 'No-shows'], rows: months.map((m) => [m.month, fmtN(m.completed), fmtN(m.no_show)]) }}>
          {(w) => <ColChart width={w} fmt={fmtN} unitLabel="Visits" items={months.map((m) => ({ month: m.month, value: m.completed, tip: fmtN(m.completed) + ' visits' }))} />}
        </Figure>
        <Figure title="Revenue per month" caption="Completed visits, in rupees"
          table={{ cols: ['Month', 'Revenue'], rows: months.map((m) => [m.month, rupees(m.revenue_paise)]) }}>
          {(w) => <ColChart width={w} fmt={compactR} unitLabel="Revenue" items={months.map((m) => ({ month: m.month, value: m.revenue_paise, tip: rupees(m.revenue_paise) }))} />}
        </Figure>
        <Figure title="Patients by value tier and lapse risk" caption="Where lapse risk sits across value tiers" cls="wide"
          legend={RISK.map(([, c, , l]) => [c, l + ' lapse risk'] as [string, string])}
          table={{ cols: ['Value tier', 'Low', 'Medium', 'High', 'Total'], rows: stackRows.map((r) => [TIER_LABEL[r.tier], r.low, r.medium, r.high, r.total]) }}>
          {(w) => <StackChart width={w} rows={stackRows} />}
        </Figure>
      </div>
  )
}

function Dash({ d, range }: { d: DashboardData; range: number }) {
  const { openProfile } = useApp()
  const { can } = useSession()
  const k = d.kpis, a = d.awaiting_outcome, f = d.followups
  const biz = hasBusiness(d) ? d : null
  return (
    <>
      {biz && <BusinessKpis d={biz} />}

      <Card title={`Follow-ups due in the next ${f.window_days} days`} caption={f.total ? `${f.total} due${f.total > f.items.length ? ` (showing ${f.items.length})` : ''}. Reminders go only to patients who agreed to be contacted.` : ''}>
        {!f.items.length ? <div className="empty">No follow-ups are due in this window. Add one from New entry → Follow-up reminder.</div> : (
          <div className="rows">
            {f.items.map((i) => {
              const when = i.days_until === 0 ? 'today' : i.days_until === 1 ? 'tomorrow' : `in ${i.days_until} days`
              return (
                <div className="fu" key={i.reminder_id}>
                  <Who name={i.name} id={i.patient_id} sub={`${i.reason || i.title.replace(/^Follow up:\s*/, '')} · due ${dowDate(i.due_date)} (${when})`} />
                  <div className="act">
                    {i.last_sent && <Badge cls="granted">{'Reminder sent ' + (i.last_sent === d.today ? 'today' : i.last_sent)}</Badge>}
                    {i.can_send ? <ReminderButton item={i} label={i.last_sent ? 'Send again' : 'Send reminder'} />
                      : <>
                        <span className="sub2">{i.blocked_reason}</span>
                        {i.consent_status !== 'granted' && can('consent.update') && <button className="ghost" type="button" onClick={() => openProfile(i.patient_id)}>Update consent</button>}
                      </>}
                    <DoneButton item={i} name={i.name} from="dash" patientId={i.patient_id} />
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </Card>

      <Card title="Appointments awaiting an outcome" caption={a.total ? `${a.total} past appointment${a.total > 1 ? 's are' : ' is'} still marked as scheduled${a.total > a.items.length ? ` (showing the ${a.items.length} most recent)` : ''}.` : ''}>
        {!a.items.length ? <div className="empty">Every past appointment has an outcome.</div> : (
          <div className="rows">
            {a.items.map((v) => (
              <div className="fu" key={v.visit_id}>
                <Who name={v.name} id={v.patient_id} sub={`${dowDate(v.date, v.time)} (${v.days_ago} day${v.days_ago > 1 ? 's' : ''} ago)${v.treatment ? ' · ' + v.treatment : ''}`} />
                <div className="act"><OutcomeButton visit={v} name={v.name} from="dash" /></div>
              </div>
            ))}
          </div>
        )}
      </Card>

      {biz && <BusinessCharts d={biz} range={range} />}

      <div className="charts">
        {biz && <ListCard title="High-value patients to re-engage" caption="High lapse risk, still in treatment, highest lifetime revenue first" items={biz.attention}
          row={(x) => [x.name, `${x.days_since_last_visit} days · ${rupees(x.lifetime_revenue_paise)}`]} empty="No high-value patients at risk." />}
        <ListCard title="Upcoming appointments" caption={`Scheduled for the next 7 days: ${fmtN(k.upcoming_7d)}${k.upcoming_7d > d.upcoming.length ? ` (showing the next ${d.upcoming.length})` : ''}`}
          items={d.upcoming} row={(v) => [v.name, `${dowDate(v.date, v.time)} · ${v.treatment || ''}`]} empty="Nothing scheduled in the next 7 days." />
        <Card title="Overdue follow-ups" caption={k.overdue_followups ? `${fmtN(k.overdue_followups)} pending and past their due date${k.overdue_followups > d.overdue.length ? ` (showing the ${d.overdue.length} most overdue)` : ''}.` : ''}>
          {!d.overdue.length ? <div className="empty">No overdue follow-ups.</div> : (
            <div className="rows">
              {d.overdue.map((r) => (
                <div className="fu" key={r.reminder_id}>
                  <Who name={r.name} id={r.patient_id} sub={`${r.title} · ${dayDiff(d.today, r.due_date)} days late`} />
                  <div className="act"><DoneButton item={r} name={r.name} from="dash" patientId={r.patient_id} /></div>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </>
  )
}

export default function Dashboard() {
  const { can } = useSession()
  const { tab, dashStale, dashRefresh, markDashFresh, setClinicToday } = useApp()
  const [dash, setDash] = useState<DashboardData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [range, setRange] = useState(12)
  const seq = useRef(0), at = useRef(0), seen = useRef(dashRefresh), have = useRef(false)
  const allowed = can('dashboard.view')

  const load = useCallback(async () => {
    if (!allowed) return
    const mine = ++seq.current
    setLoading(true)   // hold the previous render, dimmed: no skeleton, no layout jump
    try {
      const j = await api<DashboardData>('/api/dashboard')
      if (mine !== seq.current) return
      setDash(j); setError(''); have.current = true; at.current = Date.now(); setClinicToday(j.today); markDashFresh()
    } catch (e) {
      if (mine === seq.current) setError((e as Error).message)
    } finally {
      if (mine === seq.current) setLoading(false)
    }
  }, [allowed, markDashFresh, setClinicToday])

  useEffect(() => {
    const forced = seen.current !== dashRefresh
    seen.current = dashRefresh
    if (forced || (tab === 'dash' && (!have.current || dashStale || Date.now() - at.current > 60000))) void load()
  }, [tab, dashStale, dashRefresh, load])

  return (
    <div className={'scrollpanel dash' + (loading ? ' loading' : '')} id="dash">
      <div className="dw">
        {error && <div className="msg err">{error}</div>}
        {dash && !error && <Overview d={dash} />}
        <div className="dhead" style={{ marginTop: 8 }}>
          {(!dash || dash.business) && <h2 className="text-base font-bold">Retention analytics</h2>}
          <div className="filters ml-auto" id="dfilters">
            {(!dash || dash.business) && <><span>Months shown</span>
            <span className="seg" role="group" aria-label="Months shown">
              {[6, 12].map((n) => <button key={n} id={'r' + n} type="button" className={range === n ? 'on' : ''} onClick={() => setRange(n)}>{n}</button>)}
            </span></>}
            <button className="ghost sm" id="drefresh" type="button" onClick={() => void load()}>Refresh</button>
          </div>
        </div>
        <div className="meta" id="dmeta" style={{ margin: 0 }}>
          {dash && (!dash.business ? `Appointments and follow-ups for today, ${dash.today}.` : dash.as_of === dash.today ? `All figures are as of today, ${dash.today}.`
            : `Retention metrics are measured as of ${dash.as_of} (pinned snapshot). Appointments and follow-ups use today, ${dash.today}.`)}
        </div>
        <div id="dbody">
          {dash && !error && <Dash d={dash} range={range} />}
        </div>
      </div>
    </div>
  )
}
