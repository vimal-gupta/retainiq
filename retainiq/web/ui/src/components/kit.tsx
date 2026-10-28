// The design kit from the approved dashboard mockup (cards with an icon tile, KPI cards, tinted badges, underline tabs, segmented filters,
// sparklines). Written in Tailwind utilities on the app's colour tokens, so light and dark themes follow the OS like everything else.
import { TrendingDown, TrendingUp, Search, type LucideIcon } from 'lucide-react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'

export const cx = (...a: (string | false | null | undefined)[]) => a.filter(Boolean).join(' ')

export const KCard = ({ className, children, id }: { className?: string; children: ReactNode; id?: string }) => (
  <section id={id} className={cx('rounded-xl border border-border bg-card shadow-card', className)}>{children}</section>
)

export const CardHead = ({ icon: Icon, title, sub, right }: { icon: LucideIcon; title: ReactNode; sub?: ReactNode; right?: ReactNode }) => (
  <header className="flex items-center justify-between gap-3 px-4 pb-3 pt-4">
    <div className="flex min-w-0 items-center gap-2.5">
      <span className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-accent-soft text-accent"><Icon size={16} aria-hidden="true" /></span>
      <div className="min-w-0"><h3 className="truncate text-[14px] font-semibold leading-tight">{title}</h3>{sub && <p className="truncate text-xs text-muted">{sub}</p>}</div>
    </div>
    {right}
  </header>
)

export type Tone = 'good' | 'warn' | 'bad' | 'info' | 'neutral' | 'accent' | 'wa' | 'sms'
const tones: Record<Tone, string> = {
  good: 'bg-good-bg text-good', warn: 'bg-warn-bg text-warn', bad: 'bg-bad-bg text-bad', info: 'bg-info-bg text-info', neutral: 'bg-soft text-muted',
  accent: 'bg-accent-soft text-accent', wa: 'bg-wa-bg text-wa', sms: 'bg-sms-bg text-sms',
}
export const KBadge = ({ tone = 'neutral', icon: Icon, children }: { tone?: Tone; icon?: LucideIcon; children: ReactNode }) => (
  <span className={cx('inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[11px] font-semibold', tones[tone])}>{Icon && <Icon size={11} aria-hidden="true" />}{children}</span>
)

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'outline' | 'ghost'; icon?: LucideIcon }
export const KBtn = ({ variant = 'ghost', icon: Icon, children, className, ...p }: BtnProps) => (
  <button type="button" {...p} className={cx(
    '!min-h-0 inline-flex items-center justify-center gap-1.5 whitespace-nowrap !rounded-md !px-2.5 !py-1.5 !text-xs !font-semibold transition-colors disabled:opacity-50',
    variant === 'primary' ? '!border-0 !bg-accent !text-accent-fg hover:opacity-90'
      : variant === 'outline' ? '!border !border-border !bg-card !text-fg hover:!bg-soft'
      : '!border-0 !bg-transparent !text-muted hover:!bg-soft hover:!text-fg', className)}>
    {Icon && <Icon size={13} aria-hidden="true" />}{children}
  </button>
)

export const KTabs = ({ tabs, value, onChange, label }: { tabs: { id: string; label: string; count?: number }[]; value: string; onChange: (id: string) => void; label?: string }) => (
  <div role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto border-b border-border px-3">
    {tabs.map((t) => (
      <button key={t.id} id={'qt-' + t.id} type="button" role="tab" aria-selected={value === t.id} onClick={() => onChange(t.id)}
        className={cx('-mb-px !min-h-0 flex items-center gap-1.5 whitespace-nowrap !rounded-none !border-0 !border-b-2 !bg-transparent !px-2.5 !py-2.5 !text-[13px] !font-semibold',
          value === t.id ? '!border-accent !text-fg' : '!border-transparent !text-muted hover:!text-fg')}>
        {t.label}
        {t.count != null && <span className={cx('rounded px-1.5 text-[11px] tabular-nums', value === t.id ? 'bg-accent-soft text-accent' : 'bg-soft')}>{t.count}</span>}
      </button>
    ))}
  </div>
)

export const KSeg = ({ options, value, onChange, label, idPrefix = '' }: { options: string[]; value: string; onChange: (v: string) => void; label: string; idPrefix?: string }) => (
  <div role="group" aria-label={label} className="inline-flex rounded-md border border-border bg-soft p-0.5">
    {options.map((o) => (
      <button key={o} id={idPrefix + o.toLowerCase().replace(/\s+/g, '-')} type="button" aria-pressed={value === o} onClick={() => onChange(o)}
        className={cx('!min-h-0 !rounded !px-2.5 !py-1 !text-xs !font-semibold', value === o ? '!border-0 !bg-card !text-fg shadow-card' : '!border-0 !bg-transparent !text-muted hover:!text-fg')}>{o}</button>
    ))}
  </div>
)

const HUES = ['#0f766e', '#0e7490', '#4d7c0f', '#7c5a0f', '#475569', '#9a3412']
export const Avatar = ({ name, size = 36 }: { name: string; size?: number }) => {
  const h = HUES[((name.charCodeAt(0) || 0) + name.length) % HUES.length]
  const initials = name.split(/\s+/).filter(Boolean).map((s) => s[0]).slice(0, 2).join('').toUpperCase()
  return <span aria-hidden="true" className="grid shrink-0 place-items-center rounded-full font-semibold text-white" style={{ width: size, height: size, background: h, fontSize: size * 0.36 }}>{initials || '?'}</span>
}

export const Spark = ({ data, w = 96, h = 28, label = 'trend' }: { data: number[]; w?: number; h?: number; label?: string }) => {
  if (data.length < 2) return null
  const min = Math.min(...data), max = Math.max(...data), r = max - min || 1
  const pts = data.map((v, i): [number, number] => [(i * (w - 6)) / (data.length - 1) + 3, h - 4 - ((v - min) / r) * (h - 8)])
  const d = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ')
  const last = pts[pts.length - 1]
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} role="img" aria-label={label} className="shrink-0">
      <path d={`${d} L${last[0]} ${h} L${pts[0][0]} ${h}Z`} fill="var(--accent)" opacity=".12" />
      <path d={d} fill="none" stroke="var(--accent)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={last[0]} cy={last[1]} r="3" fill="var(--accent)" stroke="var(--card)" strokeWidth="2" />
    </svg>
  )
}

export const Kpi = ({ icon: Icon, label, value, children, foot, spark, id }: { icon: LucideIcon; label: string; value: ReactNode; children?: ReactNode; foot?: ReactNode; spark?: ReactNode; id?: string }) => (
  <KCard className="p-4" id={id}>
    <div className="flex items-start justify-between gap-2">
      <div className="flex items-center gap-2 text-xs font-semibold text-muted"><Icon size={14} aria-hidden="true" />{label}</div>{spark}
    </div>
    <div className="mt-2 text-[28px] font-bold leading-none tracking-tight tabular-nums">{value}</div>
    {children}
    {foot && <div className="mt-2.5 text-xs text-muted">{foot}</div>}
  </KCard>
)

/** A change against the previous period. The arrow carries the direction, so colour is never the only signal. */
export const Delta = ({ v, suffix = '', invert }: { v: number; suffix?: string; invert?: boolean }) => {
  const up = v >= 0, good = invert ? !up : up
  return (
    <span className={cx('inline-flex items-center gap-0.5 text-xs font-semibold tabular-nums', good ? 'text-good' : 'text-bad')}>
      {up ? <TrendingUp size={13} aria-hidden="true" /> : <TrendingDown size={13} aria-hidden="true" />}{up ? '+' : '−'}{Math.abs(v)}{suffix}
    </span>
  )
}

export const SearchBox = ({ id, placeholder, value, onChange, kbd, className }: { id: string; placeholder: string; value: string; onChange: (v: string) => void; kbd?: string; className?: string }) => (
  <label htmlFor={id} className={cx('!flex-row !items-center !gap-2 rounded-md border border-border bg-soft px-2.5 py-1.5 focus-within:border-accent', className)}>
    <Search size={14} className="shrink-0 text-muted" aria-hidden="true" />
    <input id={id} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} autoComplete="off"
      className="!min-h-0 !w-auto min-w-0 flex-1 !border-0 !bg-transparent !p-0 !text-[13px] outline-none placeholder:text-muted" />
    {kbd && <kbd className="hidden rounded border border-border px-1 font-mono text-[10px] text-muted sm:block">{kbd}</kbd>}
  </label>
)
