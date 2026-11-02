import { Activity, CalendarDays, Megaphone, Radio, Repeat, Star, UserPlus } from 'lucide-react'
import { useApp } from '../../app/AppContext'
import { useSession } from '../../app/session'
import { CardHead, KBadge, KBtn, KCard, cx } from '../../components/kit'
import { dowDate, fmtN } from '../../lib/format'
import type { DashboardData, SlotStatus } from './types'

const hourLabel = (h: number) => `${h % 12 || 12}${h < 12 ? 'a' : 'p'}`
const SLOT_STYLE: Record<SlotStatus | 'off', string> = {
  booked: 'bg-accent', partial: 'bg-accent/40', cancelled: 'bg-warn-bg border border-warn', open: 'bg-soft border border-dashed border-border', off: 'bg-transparent',
}
const SLOT_LABEL: Record<SlotStatus, string> = { booked: 'booked', partial: 'partly booked', cancelled: 'cancelled, free', open: 'open' }

/** Today's provider hours as a strip of one-hour cells, with the day's fill rate. */
export function ScheduleWidget({ d }: { d: DashboardData }) {
  const { can } = useSession()
  const sc = d.schedule, t = d.today_appointments
  const hours = sc.first_hour == null || sc.last_hour == null ? [] : Array.from({ length: sc.last_hour - sc.first_hour + 1 }, (_, i) => sc.first_hour! + i)
  return (
    <KCard id="schedulecard">
      <CardHead icon={CalendarDays} title="Provider schedule" sub={`Today, ${dowDate(d.today)}`}
        right={sc.fill_rate != null ? <span className="text-lg font-bold tabular-nums">{Math.round(sc.fill_rate * 100)}%<span className="ml-1 text-xs font-medium text-muted">filled</span></span> : undefined} />
      <div className="px-4 pb-4">
        {!sc.providers.length ? (
          <p className="text-[13px] text-muted">{can('providers.manage') ? 'Add providers in Settings to see their schedule and how full the day is.' : 'No provider schedule for today.'}</p>
        ) : (
          <>
            <div className="grid gap-x-2 gap-y-2" style={{ gridTemplateColumns: `minmax(84px, 120px) repeat(${hours.length}, minmax(0, 1fr))` }} role="table" aria-label="Provider schedule today">
              <span />
              {hours.map((h) => <span key={h} role="columnheader" className="text-center text-[10px] tabular-nums text-muted">{hourLabel(h)}</span>)}
              {sc.providers.map((p) => (
                <div key={p.provider_id} className="contents" role="row">
                  <div className="min-w-0 self-center" role="rowheader"><div className="truncate text-xs font-semibold">{p.name}</div><div className="text-[10px] tabular-nums text-muted">{p.fill_rate == null ? '' : Math.round(p.fill_rate * 100) + '% booked'}</div></div>
                  {hours.map((h) => {
                    const slot = p.slots.find((x) => x.hour === h)
                    return <span key={h} role="cell" title={slot ? `${hourLabel(h)} · ${SLOT_LABEL[slot.status]}` : 'not working'} className={cx('h-7 rounded', SLOT_STYLE[slot?.status ?? 'off'])}><span className="sr-only">{slot ? SLOT_LABEL[slot.status] : 'not working'}</span></span>
                  })}
                </div>
              ))}
            </div>
            <div className="mt-3 flex flex-wrap gap-3 text-[11px] text-muted">
              <span className="flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-accent" />Booked</span>
              <span className="flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-accent/40" />Partly booked</span>
              <span className="flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm border border-dashed border-border bg-soft" />Open</span>
              <span className="flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm border border-warn bg-warn-bg" />Cancelled</span>
            </div>
          </>
        )}
        <p className="mt-2.5 text-xs tabular-nums text-muted">{t.total} appointment{t.total === 1 ? '' : 's'} today · {t.completed} completed · {t.scheduled} still scheduled · {t.cancelled + t.no_show} cancelled or no-show</p>
      </div>
    </KCard>
  )
}

const SEQ_ICON = { recall: Repeat, post_care: Activity, review_request: Star, custom: Megaphone } as const

export function SequenceWidget({ seqs }: { seqs: NonNullable<DashboardData['sequences']> }) {
  const { setTab } = useApp()
  const running = seqs.filter((s) => s.active).length
  return (
    <KCard id="seqcard">
      <CardHead icon={Repeat} title="Automated sequences" sub={`${running} running now · messages wait for your approval`} right={running ? <KBadge tone="good" icon={Radio}>Live</KBadge> : <KBadge>Off</KBadge>} />
      <ul className="space-y-4 px-4 pb-4">
        {seqs.map((s) => {
          const Icon = SEQ_ICON[s.kind as keyof typeof SEQ_ICON] ?? Repeat
          const pct = s.completion_rate == null ? 0 : Math.round(s.completion_rate * 100)
          return (
            <li key={s.sequence_id}>
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold"><Icon size={14} className="shrink-0 text-accent" aria-hidden="true" /><span className="truncate">{s.name}</span>{!s.active && <KBadge>Off</KBadge>}</span>
                <span className="shrink-0 text-xs tabular-nums text-muted"><b className="text-fg">{fmtN(s.active_enrolments ?? 0)}</b> patients</span>
              </div>
              <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-soft" role="img" aria-label={`${pct}% completed`}><div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: pct + '%' }} /></div>
              <div className="mt-1 flex justify-between text-[11px] tabular-nums text-muted"><span>{(s.steps_due ?? 0) > 0 ? `${s.steps_due} waiting to send` : `${fmtN(s.steps_sent ?? 0)} sent`}</span><span>{s.completion_rate == null ? 'No one finished yet' : `${pct}% completed`}</span></div>
            </li>
          )
        })}
      </ul>
      <div className="flex justify-end border-t border-border px-4 py-2.5"><KBtn variant="outline" onClick={() => setTab('outreach')}>Open outreach</KBtn></div>
    </KCard>
  )
}

const SOURCE_LABEL: Record<string, string> = { whatsapp: 'WhatsApp (direct)', ad: 'Ads', google: 'Google', instagram: 'Instagram', referral: 'Referral', walk_in: 'Walk-in', website: 'Website', unknown: 'Unknown' }
const sourceLabel = (s: string) => SOURCE_LABEL[s] ?? s.replace(/_/g, ' ')

/** Enquiries to patients: how many became patients, came, and came back, and where they heard of the clinic. */
export function LeadFunnelWidget({ f }: { f: NonNullable<DashboardData['lead_funnel']> }) {
  const steps: [string, number][] = [['Enquiries', f.leads], ['Became patients', f.converted], ['Came in', f.seen], ['Came back', f.returned]]
  return (
    <KCard id="leadcard">
      <CardHead icon={UserPlus} title="New enquiries" sub="From first message to a returning patient" />
      <ul className="space-y-2.5 px-4">
        {steps.map(([label, n]) => (
          <li key={label}>
            <div className="flex justify-between text-[13px]"><span>{label}</span><b className="tabular-nums">{fmtN(n)}</b></div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-soft" role="img" aria-label={`${n} of ${f.leads} enquiries`}><div className="h-full rounded-full bg-accent" style={{ width: (f.leads ? Math.round((n / f.leads) * 100) : 0) + '%' }} /></div>
          </li>
        ))}
      </ul>
      <table className="mt-3 w-full text-[12px] tabular-nums">
        <thead className="text-left text-muted"><tr><th className="px-4 py-1 font-medium">Source</th><th className="py-1 text-right font-medium">Enquiries</th><th className="py-1 text-right font-medium">Patients</th><th className="px-4 py-1 text-right font-medium">Came back</th></tr></thead>
        <tbody>{f.by_source.map((r) => <tr key={r.source} className="border-t border-border"><td className="px-4 py-1.5">{sourceLabel(r.source)}</td><td className="py-1.5 text-right">{fmtN(r.leads)}</td><td className="py-1.5 text-right">{fmtN(r.converted)}</td><td className="px-4 py-1.5 text-right">{fmtN(r.returned)}</td></tr>)}</tbody>
      </table>
    </KCard>
  )
}

const Stars = ({ n }: { n: number }) => (
  <span className="flex" role="img" aria-label={`${n} out of 5 stars`}>{[1, 2, 3, 4, 5].map((i) => <Star key={i} size={12} className={i <= n ? 'text-warn' : 'text-border'} fill={i <= n ? 'currentColor' : 'none'} aria-hidden="true" />)}</span>
)
const tagLabel = (t: string) => t.charAt(0).toUpperCase() + t.slice(1).replace(/_/g, ' ')

export function FeedbackWidget({ fb }: { fb: DashboardData['feedback'] }) {
  const { openProfile } = useApp()
  return (
    <KCard id="feedbackcard">
      <CardHead icon={Star} title="Patient feedback"
        sub={fb.responses ? `${fb.nps == null ? '' : `NPS ${fb.nps > 0 ? '+' : ''}${fb.nps} · `}CSAT ${fb.average_rating?.toFixed(1) ?? '—'} (last ${fb.window_days} days)` : `No responses in the last ${fb.window_days} days`}
        right={fb.responses ? <KBadge tone="good">{fb.responses} responses</KBadge> : undefined} />
      <ul className="divide-y divide-border">
        {!fb.recent.length && <li className="px-4 pb-4 text-[13px] text-muted">Feedback appears here as patients respond.</li>}
        {fb.recent.map((f, i) => (
          <li key={i} className="px-4 py-3">
            <div className="flex items-center justify-between gap-2">
              <button type="button" onClick={() => openProfile(f.patient_id)} className="!min-h-0 !border-0 !bg-transparent !p-0 text-left !text-[13px] !font-semibold !text-fg hover:underline">{f.name}</button>
              {f.rating != null && <Stars n={f.rating} />}
            </div>
            {f.text && <p className="mt-0.5 text-[13px] text-muted">“{f.text}”</p>}
            {f.tags.length > 0 && <div className="mt-1.5 flex flex-wrap gap-1">{f.tags.map((t) => <KBadge key={t}>{tagLabel(t)}</KBadge>)}</div>}
          </li>
        ))}
      </ul>
    </KCard>
  )
}
