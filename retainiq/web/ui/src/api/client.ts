// The only place that calls fetch. Cookies ride along; state-changing requests carry the per-session CSRF token. Responses are untrusted data.
import { uuid } from '../lib/format'

let csrf: string | null = null
let demoCode = ''
let onSessionEnded: (() => void) | null = null
let sessionActive = false

export const setCsrf = (t: string | null) => { csrf = t }
export const setDemoCode = (c: string) => { demoCode = c }
/** The session context registers here so a 401 anywhere returns to the sign-in screen. */
export const configureSession = (active: boolean, ended: (() => void) | null) => { sessionActive = active; onSessionEnded = ended }

export class ApiError extends Error {
  constructor(message: string, public status: number, public detail: unknown = null) { super(message) }
  /** Field-level messages from a rejected command: {field: message}. */
  get fieldErrors(): Record<string, string> {
    const d = this.detail as { errors?: Record<string, string> } | null
    return d && typeof d === 'object' && d.errors ? d.errors : {}
  }
  /** The message plus any field messages, as one line (what the old UI showed under a dialog). */
  get fullMessage(): string {
    const e = Object.values(this.fieldErrors).join('; ')
    return this.message + (e ? ' ' + e : '')
  }
}

export function errText(j: unknown): string {
  const d = j && typeof j === 'object' ? (j as { detail?: unknown }).detail : undefined
  if (typeof d === 'string') return d
  const m = d && typeof d === 'object' ? (d as { message?: unknown }).message : undefined
  return typeof m === 'string' && m ? m : 'Something went wrong.'
}

const headers = (): Record<string, string> => {
  const h: Record<string, string> = { 'Content-Type': 'application/json' }
  if (csrf) h['X-CSRF-Token'] = csrf
  if (demoCode) h['X-Access-Code'] = demoCode
  return h
}

async function send(path: string, method: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  let r: Response
  try {
    r = await fetch(path, { method, headers: headers(), body: body === undefined ? undefined : JSON.stringify(body), signal })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError('Network error.', 0)
  }
  if (r.status === 401 && sessionActive && !path.startsWith('/api/auth/login')) onSessionEnded?.()
  return r
}

/** JSON request. Throws ApiError (message is user-safe text; `detail` keeps the server's structure). */
export async function api<T = any>(path: string, opts: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  const r = await send(path, opts.method ?? (opts.body === undefined ? 'GET' : 'POST'), opts.body, opts.signal)
  const j = await r.json().catch(() => null)
  if (!r.ok) throw new ApiError(errText(j), r.status, j && (j as { detail?: unknown }).detail)
  return j as T
}

export async function apiBlob(path: string): Promise<Blob> {
  const r = await send(path, 'GET')
  if (!r.ok) throw new ApiError(errText(await r.json().catch(() => null)), r.status)
  return r.blob()
}

export interface CommitResult { summary: string; entity_id: string; already_committed?: boolean }
/** Every write goes through one idempotent command endpoint; the same proposal id twice is safe. */
export const commit = (kind: string, fields: Record<string, unknown>, proposalId: string = uuid()) =>
  api<CommitResult>('/api/commit', { body: { proposal_id: proposalId, kind, fields } })
