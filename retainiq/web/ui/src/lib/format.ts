// Formatting helpers shared by every feature. Money is stored in paise; dates are ISO text (YYYY-MM-DD); nothing here does clinic date math from "now".
export const fmtN = (n: number | string) => Number(n).toLocaleString('en-IN')
export const compactN = (n: number): string =>
  n >= 1e7 ? +(n / 1e7).toFixed(1) + 'Cr' : n >= 1e5 ? +(n / 1e5).toFixed(1) + 'L' : n >= 1e3 ? +(n / 1e3).toFixed(1) + 'K' : String(n)
export const compactR = (paise: number) => '₹' + compactN(Math.round(paise / 100))
export const rupees = (paise: number | null | undefined) => (paise == null ? '—' : '₹' + (paise / 100).toLocaleString('en-IN'))
export const monthName = (m: string) => new Date(Date.UTC(+m.slice(0, 4), +m.slice(5, 7) - 1, 1)).toLocaleString('en', { month: 'short', timeZone: 'UTC' })

const utc = (d: string) => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10))
export const dayDiff = (a: string, b: string) => Math.round((utc(a) - utc(b)) / 864e5)
export const dowDate = (d: string, t?: string | null) =>
  new Date(utc(d)).toLocaleString('en', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' }) + (t ? ' ' + t : '')

export const uuid = (): string =>
  crypto.randomUUID
    ? crypto.randomUUID()
    : 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
        const r = crypto.getRandomValues(new Uint8Array(1))[0] & 15
        return (c === 'x' ? r : (r & 3) | 8).toString(16)
      })

/** A patient search hit as shown in pick lists. */
export interface PatientPick { patient_id: string; name: string; detail: string; consent_status: string }
export const pickLabel = (p: PatientPick) => p.name + '  —  ' + p.detail + (p.consent_status !== 'granted' ? ` · consent: ${p.consent_status}` : '')
