import { describe, expect, it } from 'vitest'
import { guessColumns, parseCsv, parseDate, summarise, type Columns } from './count'

const TODAY = new Date(2026, 11, 28)
const cols: Columns = { patient: 0, date: 1, treatment: 2, status: 3 }
const run = (csv: string, c: Columns = cols) => summarise(parseCsv(csv).slice(1), c, TODAY)
const head = 'patient,date,treatment,status\n'

describe('reading the file', () => {
  it('handles quotes, commas, line breaks inside a field, CRLF and a byte-order mark', () => {
    expect(parseCsv('\uFEFFa,b\r\n"1,5","say ""hi""\nagain"\r\n\r\n')).toEqual([['a', 'b'], ['1,5', 'say "hi"\nagain']])
  })
  it('reads the two date formats and nothing else', () => {
    for (const ok of ['2026-03-05', '05/03/2026', '5/3/2026', '2026-03-05 10:30', '05/03/2026 10:30']) expect(parseDate(ok), ok).toEqual(new Date(2026, 2, 5))
    for (const bad of ['', '03-05-2026', '31/02/2026', '2026-13-01', '5 March 2026', '05/03/26', '2026-03-05x']) expect(parseDate(bad), bad).toBeNull()
  })
  it('guesses columns from common headers', () => {
    expect(guessColumns(['Patient ID', 'Visit Date', 'Service', 'Status'])).toEqual({ patient: 0, date: 1, treatment: 2, status: 3 })
    expect(guessColumns(['x', 'y'])).toEqual({ patient: -1, date: -1, treatment: -1, status: -1 })
  })
})

describe('counting', () => {
  it('counts each patient once, by their latest visit, in calendar months before today', () => {
    const s = run(head + 'A,2025-01-10,Acne,\nA,2026-11-01,Acne,\nB,2026-09-27,Peel,\nC,2026-09-28,Peel,\nD,28/06/2026,Peel,\nE,27/12/2025,Laser,')
    expect(s.patients).toBe(5)
    expect(s.periods).toEqual([{ months: 3, count: 3 }, { months: 6, count: 1 }, { months: 12, count: 1 }])     // B, D, E; then E; C is exactly 3 months
  })
  it('clamps the end of a month', () => {
    const s = summarise([['A', '2026-02-27'], ['B', '2026-02-28']], { patient: 0, date: 1, treatment: -1, status: -1 }, new Date(2026, 4, 31))
    expect(s.periods[0]).toEqual({ months: 3, count: 1 })
  })
  it('does not count a patient who has a visit coming, and ignores visits that did not happen', () => {
    const s = run(head + 'A,2025-01-01,Acne,completed\nA,2027-01-05,Acne,scheduled\nB,2025-01-01,Acne,\nB,2026-12-01,Acne,No Show\nC,2026-12-01,Acne,cancelled')
    expect(s.patients).toBe(2)
    expect(s.periods[2]).toEqual({ months: 12, count: 1 })
    expect(s.ignored).toBe(2)
  })
  it('breaks the figures down by the treatment at the last visit', () => {
    const s = run(head + 'A,2025-01-01,Acne,\nA,2025-02-01,Laser,\nB,2025-01-01,,\nC,2026-12-01,Laser,')
    expect(s.treatments).toEqual([{ name: 'Laser', patients: 2, missing: [1, 1, 1] }, { name: 'Not recorded', patients: 1, missing: [1, 1, 1] }])
  })
  it('reports the rows it could not read, by line number', () => {
    const s = run(head + ',2025-01-01,x,\nB,soon,x,\nC,2025-01-01,x,')
    expect(s.skipped).toEqual([{ line: 2, reason: 'no patient reference' }, { line: 3, reason: 'date not recognised: soon' }])
    expect(s.patients).toBe(1)
  })
  it('treats the same reference in another case as one patient', () => {
    expect(run(head + 'ab-1,2025-01-01,x,\nAB-1 ,2025-02-01,x,').patients).toBe(1)
  })
})
