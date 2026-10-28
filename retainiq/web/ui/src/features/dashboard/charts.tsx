// Charts as React SVG: thin marks, 4px rounded data-ends, hairline grid, selective labels. Tooltips share one element (useTip) and work on hover and focus.
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTip } from '../../components/Tooltip'
import { compactN, compactR, fmtN, monthName } from '../../lib/format'
import type { LapseRow } from './types'

/** Width of an element, tracked with ResizeObserver; `min` is used where there is no layout (jsdom, hidden panel). */
export function useWidth<T extends HTMLElement>(min: number) {
  const ref = useRef<T>(null)
  const [w, setW] = useState(0)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const set = () => setW(el.clientWidth)
    set()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(set)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, Math.max(w, min)] as const
}

/** A chart card: title, caption, optional legend, and a table twin. It opens as the table; the toggle button swaps. */
export function Figure({ title, caption, legend, cls, table, children }: {
  title: string; caption?: string; legend?: [string, string][]; cls?: string
  table: { cols: string[]; rows: (string | number)[][] }; children: (width: number) => ReactNode
}) {
  const [asTable, setAsTable] = useState(true)
  const tip = useTip()
  const [host, width] = useWidth<HTMLDivElement>(260)
  return (
    <section className={'fig ' + (cls ?? '')}>
      <header>
        <h2>{title}</h2>
        <button className="tg" type="button" aria-pressed={asTable} onClick={() => { tip.hide(); setAsTable(!asTable) }}>{asTable ? 'Chart' : 'Table'}</button>
      </header>
      {caption && <div className="cap">{caption}</div>}
      {legend && <div className="legend">{legend.map(([c, l]) => <span key={l}><i style={{ background: c }} />{l}</span>)}</div>}
      <div ref={host}>
        {asTable ? (
          <table className="dt">
            <thead><tr>{table.cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
            <tbody>{table.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
          </table>
        ) : children(width)}
      </div>
    </section>
  )
}

interface HitProps { x: number; y: number; width: number; height: number; label: string; lines: string[]; onLift: (on: boolean) => void }
function Hit({ x, y, width, height, label, lines, onLift }: HitProps) {
  const tip = useTip()
  return (
    <rect x={x} y={y} width={width} height={height} className="hit" fill="transparent" tabIndex={0} role="img" aria-label={label}
      onPointerMove={(e) => { onLift(true); tip.show(lines, e.clientX, e.clientY) }}
      onPointerLeave={() => { onLift(false); tip.hide() }}
      onFocus={(e) => { onLift(true); const r = e.currentTarget.getBoundingClientRect(); tip.show(lines, r.left + r.width / 2, r.top) }}
      onBlur={() => { onLift(false); tip.hide() }} />
  )
}

export interface ColItem { month: string; value: number; tip: string }
/** Column chart: <=24px bars, 4px rounded data-end, square at the baseline, labels only at the peak and the latest value. */
export function ColChart({ items, fmt, unitLabel, width }: { items: ColItem[]; fmt: (n: number) => string; unitLabel: string; width: number }) {
  const [lift, setLift] = useState<number | null>(null)
  const W = width, H = 232, m = { l: 42, r: 8, t: 18, b: 42 }, iw = W - m.l - m.r, ih = H - m.t - m.b, n = items.length
  const top = Math.max(...items.map((i) => i.value), 1), step = Math.pow(10, Math.floor(Math.log10(top / 4)))
  const nice = [1, 2, 2.5, 5, 10].map((k) => k * step).find((k) => k * 4 >= top) || step * 10, max = nice * 4
  const band = iw / n, bw = Math.min(24, band * 0.62), skip = band < 30 ? 2 : 1
  const peak = items.reduce((a, b, i) => (b.value > items[a].value ? i : a), 0)
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={unitLabel + ' by month'}>
      {[0, 1, 2, 3, 4].map((i) => {
        const y = m.t + ih - (ih * i) / 4
        return (
          <g key={i}>
            <line x1={m.l} x2={W - m.r} y1={y} y2={y} stroke={i ? 'var(--grid)' : 'var(--axis)'} strokeWidth={1} />
            <text x={m.l - 6} y={y + 4} textAnchor="end" fontSize={11} fill="var(--tick)">{unitLabel === 'Revenue' ? compactR((max * i) / 4) : compactN((max * i) / 4)}</text>
          </g>
        )
      })}
      {items.map((it, i) => {
        const x = m.l + band * i + (band - bw) / 2, hgt = (it.value / max) * ih, y = m.t + ih - hgt, r = Math.min(4, hgt / 2), base = m.t + ih
        const d = hgt > 0 ? `M${x},${base}V${y + r}Q${x},${y} ${x + r},${y}H${x + bw - r}Q${x + bw},${y} ${x + bw},${y + r}V${base}Z` : ''
        const mx = m.l + band * i + band / 2
        const name = monthName(it.month) + ' ' + it.month.slice(0, 4)
        return (
          <g key={it.month}>
            <path d={d} fill="var(--series-1)" className={lift === i ? 'lift' : undefined} />
            {it.value > 0 && (i === peak || i === n - 1) && (
              <text x={x + bw / 2} y={y - 5} textAnchor={i === n - 1 && i !== peak && band < 30 ? 'end' : 'middle'} fontSize={11} fill="var(--fg)">{fmt(it.value)}</text>
            )}
            {i % skip === (n - 1) % skip && <text x={mx} y={H - m.b + 16} textAnchor="middle" fontSize={11} fill="var(--tick)">{monthName(it.month)}</text>}
            {i % skip === (n - 1) % skip && (it.month.endsWith('-01') || i === 0) && <text x={mx} y={H - m.b + 30} textAnchor="middle" fontSize={11} fill="var(--tick)">{it.month.slice(0, 4)}</text>}
            <Hit x={m.l + band * i} y={m.t} width={band} height={ih + 2} label={`${name}: ${it.tip}`} lines={[it.tip, name]} onLift={(on) => setLift(on ? i : null)} />
          </g>
        )
      })}
    </svg>
  )
}

export const RISK = [['low', 'var(--ord-low)', 'var(--ord-low-ink)', 'Low'], ['medium', 'var(--ord-mid)', 'var(--ord-mid-ink)', 'Medium'], ['high', 'var(--ord-high)', 'var(--ord-high-ink)', 'High']] as const
export const TIER_LABEL: Record<string, string> = { high: 'High value', medium: 'Medium value', low: 'Low value' }

/** Stacked horizontal bar: ordinal ramp, 2px surface gaps, inline value only where it fits, total at the tip. */
export function StackChart({ rows, width }: { rows: (LapseRow & { total: number })[]; width: number }) {
  const [lift, setLift] = useState<string | null>(null)
  const W = Math.max(width, 280), narrow = W < 420, lw = narrow ? 60 : 96, m = { l: lw, r: 40 }, rowH = 40, H = rows.length * rowH + 8
  const iw = W - m.l - m.r, max = Math.max(...rows.map((r) => r.total), 1)
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Patients by value tier and lapse risk">
      <line x1={m.l} x2={m.l} y1={0} y2={H} stroke="var(--axis)" strokeWidth={1} />
      {rows.map((r, i) => {
        const y = i * rowH + 8, bh = 24
        const segs = RISK.map(([k, c, ink, lab]) => ({ k, c, ink, lab, v: r[k] })).filter((s) => s.v > 0)
        let x = m.l
        const nodes = segs.map((sg, j) => {
          const w = (sg.v / max) * iw, last = j === segs.length - 1, gap = last ? 0 : 2, wd = Math.max(w - gap, 1), rr = 4, x0 = x, id = r.tier + sg.k
          const d = last
            ? `M${x0},${y}H${x0 + wd - rr}Q${x0 + wd},${y} ${x0 + wd},${y + rr}V${y + bh - rr}Q${x0 + wd},${y + bh} ${x0 + wd - rr},${y + bh}H${x0}Z`
            : `M${x0},${y}h${wd}v${bh}h${-wd}Z`
          const txt = String(sg.v)
          x += w
          return (
            <g key={sg.k}>
              <path d={d} fill={sg.c} className={lift === id ? 'lift' : undefined} />
              {wd >= txt.length * 7 + 14 && <text x={x0 + wd / 2} y={y + bh / 2 + 4} textAnchor="middle" fontSize={11} fill={sg.ink}>{txt}</text>}
              <Hit x={x0 - (j ? 1 : 0)} y={y - 6} width={w + 1} height={bh + 12} label={`${TIER_LABEL[r.tier]}, ${sg.lab} lapse risk: ${sg.v} patients`}
                lines={[`${fmtN(sg.v)} patients`, `${TIER_LABEL[r.tier]} · ${sg.lab.toLowerCase()} lapse risk`, `${Math.round((sg.v / r.total) * 100)}% of this tier`]}
                onLift={(on) => setLift(on ? id : null)} />
            </g>
          )
        })
        return (
          <g key={r.tier}>
            <text x={m.l - 8} y={y + bh / 2 + 4} textAnchor="end" fontSize={12} fill="var(--fg)">{narrow ? r.tier[0].toUpperCase() + r.tier.slice(1) : TIER_LABEL[r.tier]}</text>
            {nodes}
            <text x={x + 6} y={y + bh / 2 + 4} fontSize={12} fill="var(--tick)">{fmtN(r.total)}</text>
          </g>
        )
      })}
    </svg>
  )
}
