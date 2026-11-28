import { CalendarDays, CalendarRange, DollarSign, Inbox as InboxIcon, Megaphone, Repeat } from 'lucide-react'
import { useEffect } from 'react'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { Delta, KBadge, Kpi, Spark } from '../../components/kit'
import { dowDate, fmtN, monthName, rupees } from '../../lib/format'
import { MessagingQueue, ago } from './MessagingQueue'
import { hasBusiness, type BusinessData, type DashboardData } from './types'
import { FeedbackWidget, LeadFunnelWidget, ScheduleWidget, SequenceWidget } from './Widgets'

const hello = () => { const h = new Date().getHours(); return h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening' }
const monthLabel = (m: string) => `${monthName(m)} ${m.slice(0, 4)}`
const round1 = (x: number) => Math.round(x * 10) / 10

/** The first screen from the design: greeting, four headline figures, the messaging queue and the operational widgets. */
export function Overview({ d }: { d: DashboardData }) {
  const { user, can } = useSession()
  const { setNotices, setTab } = useApp()
  const k = d.kpis, a = d.awaiting_outcome, t = d.today_appointments
  const waiting = d.waiting?.count ?? d.waiting_replies ?? 0
  const seqDue = (d.sequences ?? []).reduce((n, s) => n + (s.steps_due ?? 0), 0)
  useEffect(() => { setNotices({ waiting, overdue: k.overdue_followups, awaiting: a.total, sequences: seqDue }) }, [waiting, k.overdue_followups, a.total, seqDue, setNotices])

  const next = d.upcoming.find((u) => u.date >= d.today)
  const needs = waiting + k.overdue_followups + a.total
  const biz = hasBusiness(d) ? d : null
  const first = (user?.name ?? '').split(' ')[0]
  const bar: [number, string][] = [[t.completed, 'var(--ok)'], [t.scheduled, 'var(--accent)'], [t.cancelled + t.no_show, 'var(--err)']]

  return (
    <div className="space-y-4" id="overview">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold tracking-tight">{hello()}{first ? `, ${first}` : ''}</h1>
          <p className="text-[13px] text-muted">{dowDate(d.today)} · {waiting ? `${waiting} conversation${waiting === 1 ? ' is' : 's are'} waiting on a reply` : 'No conversations waiting on a reply'}</p>
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi id="kpi-today" icon={CalendarDays} label="Today's appointments" value={fmtN(t.total)}
          foot={<span className="tabular-nums">{next ? `Next: ${next.name} · ${dowDate(next.date, next.time)}` : 'Nothing else scheduled this week'}</span>}>
          <div className="mt-3 flex h-1.5 gap-0.5 overflow-hidden rounded-full bg-soft" role="img" aria-label={`${t.completed} completed, ${t.scheduled} still scheduled, ${t.cancelled + t.no_show} cancelled or no-show`}>
            {bar.filter(([n]) => n > 0).map(([n, c], i) => <i key={i} style={{ flex: n, background: c }} />)}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-3 text-[11px] tabular-nums text-muted"><span>{t.completed} done</span><span>{t.scheduled} scheduled</span><span className={t.cancelled + t.no_show ? 'text-bad' : ''}>{t.cancelled + t.no_show} cancelled / no-show</span></div>
        </Kpi>

        <Kpi id="kpi-action" icon={InboxIcon} label="Action required" value={fmtN(needs)} spark={k.overdue_followups ? <KBadge tone="bad">{k.overdue_followups} overdue</KBadge> : undefined}
          foot={d.waiting?.oldest ? `Oldest unanswered: ${ago(d.waiting.oldest.at)} (${d.waiting.oldest.name})` : 'No unanswered messages'}>
          <div className="mt-3 flex flex-wrap gap-x-3 text-[11px] tabular-nums text-muted">
            <button type="button" onClick={() => can('inbox.view') && setTab('inbox')} className="!min-h-0 !border-0 !bg-transparent !p-0 !text-[11px] !text-muted"><b className="text-fg">{waiting}</b> to reply</button>
            <span><b className="text-fg">{k.overdue_followups}</b> overdue follow-ups</span><span><b className="text-fg">{a.total}</b> to close out</span>
          </div>
        </Kpi>

        {biz ? <BusinessTiles d={biz} /> : <>
          <Kpi id="kpi-week" icon={CalendarRange} label="Next 7 days" value={fmtN(k.upcoming_7d)} foot="scheduled appointments" />
          {can('outreach.view') && <Kpi id="kpi-send" icon={Megaphone} label="Messages to send" value={fmtN(seqDue)} foot="from your outreach sequences, waiting for you" />}
        </>}
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        {can('inbox.view') ? <MessagingQueue /> : <div />}
        <div className="space-y-4">
          <ScheduleWidget d={d} />
          {can('outreach.view') && !!d.sequences?.length && <SequenceWidget seqs={d.sequences} />}
          {biz && !!biz.lead_funnel.leads && <LeadFunnelWidget f={biz.lead_funnel} />}
          {biz && <FeedbackWidget fb={biz.feedback} />}
        </div>
      </div>
    </div>
  )
}

/** Retention and recovered revenue: the two headline figures that only the business view carries. */
function BusinessTiles({ d }: { d: DashboardData & BusinessData }) {
  const ret = d.retention, rec = d.recovered
  const retSeries = d.retention_series.filter((r) => r.rate != null).map((r) => (r.rate as number) * 100)
  const retDelta = ret.rate != null && ret.previous_rate != null ? round1((ret.rate - ret.previous_rate) * 100) : null
  const recDelta = rec.previous_paise ? round1(((rec.paise - rec.previous_paise) / rec.previous_paise) * 100) : null
  return (
    <>
    <Kpi id="kpi-retention" icon={Repeat} label="Monthly retention" value={ret.rate == null ? '—' : (ret.rate * 100).toFixed(1) + '%'} spark={<Spark data={retSeries} label="Retention, last 12 months" />}
      foot={ret.month ? `Of ${fmtN(ret.base_patients)} patients seen a year ago, the share seen again (12 months to ${monthLabel(ret.month)})` : 'Not enough visit history yet'}>
      {retDelta != null && <div className="mt-2 flex items-center gap-1.5"><Delta v={retDelta} suffix=" pts" /><span className="text-xs text-muted">vs. previous month</span></div>}
    </Kpi>

    <Kpi id="kpi-recovered" icon={DollarSign} label="Recovered revenue" value={rupees(rec.paise)} spark={<Spark data={rec.series.map((p) => p.paise / 100)} label="Recovered revenue, last 6 months" />}
      foot={`${fmtN(rec.visits)} visit${rec.visits === 1 ? '' : 's'} in ${monthLabel(rec.month)} within 14 days of a recall message`}>
      {recDelta != null && <div className="mt-2 flex items-center gap-1.5"><Delta v={recDelta} suffix="%" /><span className="text-xs text-muted">vs. previous month</span></div>}
    </Kpi>
    </>
  )
}
