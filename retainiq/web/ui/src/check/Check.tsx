import { useMemo, useState, type ChangeEvent } from 'react'
import { guessColumns, parseCsv, summarise, type Columns } from './count'

const MAX_BYTES = 5_000_000
const SAMPLE = 'patient,visit date,treatment,status\nP-001,2025-03-14,Acne,completed\nP-002,02/09/2026,Laser,completed\nP-001,2025-04-20,Acne,completed\n'
const LABELS: [keyof Columns, string, boolean][] = [['patient', 'Patient', true], ['date', 'Visit date', true], ['treatment', 'Treatment', false], ['status', 'Status', false]]
const rupees = (n: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(n)
const count = (n: number) => new Intl.NumberFormat('en-IN').format(n)

/** The public recall check. It deliberately imports nothing that talks to the server. */
export default function Check() {
  const [table, setTable] = useState<string[][] | null>(null)
  const [cols, setCols] = useState<Columns>({ patient: -1, date: -1, treatment: -1, status: -1 })
  const [err, setErr] = useState('')
  const [value, setValue] = useState('')

  const open = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''                 // so choosing the same file again, after fixing it, is noticed
    if (!file) return
    setTable(null); setErr('')
    if (file.size > MAX_BYTES) { setErr('That file is larger than 5 MB. Export fewer columns or a shorter period.'); return }
    try {
      const rows = parseCsv(await file.text())
      if (rows.length < 2) { setErr('The file has no rows under its header line.'); return }
      setCols(guessColumns(rows[0])); setTable(rows)
    } catch { setErr('The file could not be read. Save it as CSV and try again.') }
  }

  const ready = table && cols.patient >= 0 && cols.date >= 0
  const s = useMemo(() => (ready ? summarise(table.slice(1), cols, new Date()) : null), [ready, table, cols])
  const price = Number(value) > 0 ? Number(value) : 0

  return (
    <div className="scrollpanel">
      <div className="wrap">
        <div className="flex items-center justify-between gap-3"><a href="/reputation">RetainIQ</a><a className="btnlink" href="/">Clinic sign in</a></div>
        <h1 className="text-2xl font-bold">How many patients have not come back?</h1>
        <p>Choose a file of visits. It is read in your browser and <b>never uploaded</b>: this page is blocked from sending anything.</p>

        <div className="card">
          <label>Choose your visit file (CSV)<input type="file" accept=".csv,text/csv" onChange={(e) => void open(e)} /></label>
          <div className="meta">One row per visit: a patient reference and a date (YYYY-MM-DD or DD/MM/YYYY). Treatment and status help. Names and phone numbers are not needed, so leave them out.{' '}
            <a href={'data:text/csv;charset=utf-8,' + encodeURIComponent(SAMPLE)} download="sample-visits.csv">Download a sample file</a></div>
          {err && <div className="warn" role="alert">{err}</div>}
        </div>

        {table && (
          <div className="card">
            <h2>{ready ? 'Columns' : 'Choose the columns for patient and visit date'}</h2>
            <div className="row">
              {LABELS.map(([key, label, needed]) => (
                <label key={key}>{label}
                  <select value={cols[key]} onChange={(e) => setCols({ ...cols, [key]: Number(e.target.value) })}>
                    <option value={-1}>{needed ? 'Choose…' : 'None'}</option>
                    {table[0].map((h, i) => <option key={i} value={i}>{h || `Column ${i + 1}`}</option>)}
                  </select>
                </label>
              ))}
            </div>
          </div>
        )}

        {s && (
          <>
            <div className="card">
              <h2>Not seen since</h2>
              <p>{count(s.patients)} patient{s.patients === 1 ? '' : 's'} in your file. Those with a visit still to come are not counted below.</p>
              <div className="grid grid-cols-3 gap-3 text-center">
                {s.periods.map((p) => (
                  <div key={p.months}>
                    <div className="text-3xl font-bold" data-testid={`missing-${p.months}`}>{count(p.count)}</div>
                    <div className="meta">{p.months} months or more</div>
                    {price > 0 && <div className="font-semibold" data-testid={`value-${p.months}`}>{rupees(p.count * price)}</div>}
                  </div>
                ))}
              </div>
              <label>Typical value of one visit, in rupees (optional)<input inputMode="numeric" maxLength={7} value={value} onChange={(e) => setValue(e.target.value.replace(/\D/g, ''))} /></label>
              {price > 0 && <div className="meta">An illustration, not a forecast: what one more visit from each of those patients would be worth.</div>}
              {s.skipped.length > 0 && (
                <div className="warn">{count(s.skipped.length)} row{s.skipped.length === 1 ? '' : 's'} could not be read
                  {' '}(line {s.skipped.slice(0, 3).map((x) => `${x.line}: ${x.reason}`).join('; line ')}). Dates are read as day/month/year.</div>
              )}
              {s.ignored > 0 && <div className="meta">{count(s.ignored)} cancelled, missed or past unattended bookings were left out.</div>}
            </div>

            {cols.treatment >= 0 && s.treatments.length > 0 && (
              <div className="card">
                <h2>By treatment at the last visit (not seen for 3, 6, 12 months)</h2>
                <table className="dt"><thead><tr><th>Treatment</th><th>Patients</th>{s.periods.map((p) => <th key={p.months}>{p.months}+ mo</th>)}</tr></thead>
                  <tbody>{s.treatments.slice(0, 20).map((t) => <tr key={t.name}><td>{t.name}</td><td>{count(t.patients)}</td>{t.missing.map((n, i) => <td key={i}>{count(n)}</td>)}</tr>)}</tbody></table>
                <div className="meta">Some patients finished a one-off treatment, so not every one of these is lost.</div>
              </div>
            )}

            <div className="card">
              <h2>See who they are and follow up</h2>
              <p>With a RetainIQ account you get the list, and your staff send each follow-up.</p>
              <div className="actions"><a className="btnlink" href="/reputation/request">Request an account</a></div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
