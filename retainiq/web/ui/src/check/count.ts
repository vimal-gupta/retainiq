// The free recall check's arithmetic. Pure functions over the visitor's own file: nothing here (or anywhere in this page) sends it.

export const PERIODS = [3, 6, 12] as const
export interface Columns { patient: number; date: number; treatment: number; status: number }        // -1: not chosen
export interface Summary {
  patients: number
  periods: { months: number; count: number }[]
  treatments: { name: string; patients: number; missing: number[] }[]
  skipped: { line: number; reason: string }[]
  ignored: number
}

const DID_NOT_HAPPEN = new Set(['cancelled', 'canceled', 'no show', 'no_show', 'no-show', 'noshow'])
const NOT_YET = new Set(['scheduled', 'booked'])       // counts only when the date is still to come

/** RFC 4180: quoted fields may hold commas, quotes and line breaks. Blank lines are dropped. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = [], field = '', quoted = false
  const s = text.replace(/^\uFEFF/, '')
  const endRow = () => { row.push(field); field = ''; if (row.some((c) => c.trim())) rows.push(row); row = [] }
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (quoted) {
      if (c !== '"') field += c
      else if (s[i + 1] === '"') { field += '"'; i++ }
      else quoted = false
    } else if (c === '"') quoted = true
    else if (c === ',') { row.push(field); field = '' }
    else if (c === '\n' || c === '\r') { if (c === '\r' && s[i + 1] === '\n') i++; endRow() }
    else field += c
  }
  endRow()
  return rows
}

/** YYYY-MM-DD or DD/MM/YYYY, optionally followed by a time. Null for anything else, including dates that do not exist. */
export function parseDate(value: string): Date | null {
  const v = value.trim()
  const iso = /^(\d{4})-(\d{2})-(\d{2})(?:[T ]\d.*)?$/.exec(v), dmy = /^(\d{1,2})\/(\d{1,2})\/(\d{4})(?: \d.*)?$/.exec(v)
  const [y, m, d] = iso ? [+iso[1], +iso[2], +iso[3]] : dmy ? [+dmy[3], +dmy[2], +dmy[1]] : [0, 0, 0]
  if (y < 1900) return null
  const date = new Date(y, m - 1, d)
  return date.getFullYear() === y && date.getMonth() === m - 1 && date.getDate() === d ? date : null
}

const GUESSES: Record<keyof Columns, RegExp> = {
  patient: /^(patient|patient ?(id|ref|reference|code|no|number)|uhid|mrn)$/,
  date: /^(date|visit ?date|appointment ?date|visited ?on)$/,
  treatment: /^(treatment|service|procedure)$/,
  status: /^(status|visit ?status|appointment ?status)$/,
}

export function guessColumns(header: string[]): Columns {
  const names = header.map((h) => h.trim().toLowerCase().replace(/[_-]+/g, ' '))
  const find = (re: RegExp) => names.findIndex((n) => re.test(n))
  return { patient: find(GUESSES.patient), date: find(GUESSES.date), treatment: find(GUESSES.treatment), status: find(GUESSES.status) }
}

/** `months` calendar months before `today`; 31 May minus three months is the last day of February. */
function monthsBefore(today: Date, months: number): Date {
  const first = new Date(today.getFullYear(), today.getMonth() - months, 1)
  const last = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate()
  return new Date(first.getFullYear(), first.getMonth(), Math.min(today.getDate(), last))
}

/** `rows` are the data rows (no header). A patient counts once, by their latest visit. */
export function summarise(rows: string[][], cols: Columns, today: Date): Summary {
  const seen = new Map<string, { last: Date | null; treatment: string; booked: boolean }>()
  const skipped: Summary['skipped'] = []
  let ignored = 0
  rows.forEach((r, i) => {
    const cell = (col: number) => (col < 0 ? '' : (r[col] ?? '').trim())
    const who = cell(cols.patient).toLowerCase(), raw = cell(cols.date), status = cell(cols.status).toLowerCase()
    if (DID_NOT_HAPPEN.has(status)) { ignored++; return }
    const date = parseDate(raw)
    if (!who) { skipped.push({ line: i + 2, reason: 'no patient reference' }); return }
    if (!date) { skipped.push({ line: i + 2, reason: `date not recognised: ${raw.slice(0, 20) || 'empty'}` }); return }
    const future = date > today
    if (NOT_YET.has(status) && !future) { ignored++; return }
    const p = seen.get(who) ?? { last: null, treatment: '', booked: false }
    if (future) p.booked = true
    else if (!p.last || date >= p.last) { p.treatment = cell(cols.treatment) || (p.last && +date === +p.last ? p.treatment : ''); p.last = date }
    seen.set(who, p)
  })

  const cutoffs = PERIODS.map((m) => monthsBefore(today, m))
  const totals = PERIODS.map(() => 0)
  const by = new Map<string, Summary['treatments'][number]>()
  for (const p of seen.values()) {
    const name = p.treatment || 'Not recorded'
    const t = by.get(name.toLowerCase()) ?? { name, patients: 0, missing: PERIODS.map(() => 0) }
    t.patients++
    cutoffs.forEach((cut, i) => { if (!p.booked && p.last && p.last < cut) { totals[i]++; t.missing[i]++ } })
    by.set(name.toLowerCase(), t)
  }
  return {
    patients: seen.size, skipped, ignored,
    periods: PERIODS.map((months, i) => ({ months, count: totals[i] })),
    treatments: [...by.values()].sort((a, b) => b.patients - a.patients || a.name.localeCompare(b.name)),
  }
}
