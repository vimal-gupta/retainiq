// Integration harness: the real React app in jsdom against a running server and database (started by retainiq/tests/test_ui.py, which sets UI_BASE).
// Each openApp() is a fresh browser: its own cookie jar and its own render.
import { act, cleanup, render, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../app/App'
import { configureSession, setCsrf, setDemoCode } from '../api/client'
import { nav } from '../app/session'

export const env = process.env
export const BASE = env.UI_BASE ?? ''
export const PW = env.UI_PASSWORD ?? ''
const nodeFetch = globalThis.fetch

export const $ = (id: string) => document.getElementById(id) as HTMLElement
export const text = (el: Element | null = document.body) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim()
/** Wait until fn() is truthy. A timeout names the calling line, so a failing wait is easy to find. */
export const until = (fn: () => unknown, ms = 15000) => {
  const where = (new Error().stack ?? '').split('\n')[2]?.trim() ?? ''
  return waitFor(() => { if (!fn()) throw new Error('not yet') }, { timeout: ms, interval: 25, onTimeout: (e) => new Error(`timed out waiting at ${where}: ${e.message}`) })
}
export const tabs = () => ['dash', 'inbox', 'outreach', 'ask', 'entry', 'patients', 'settings', 'admin'].filter((t) => $('t-' + t))

export function openApp() {
  setCsrf(null); setDemoCode(''); configureSession(false, null)
  const jar = new Map<string, string>()
  const reloads: number[] = []
  nav.reload = () => { reloads.push(Date.now()) }
  Element.prototype.scrollIntoView = () => {}
  globalThis.fetch = (async (u: RequestInfo | URL, o: RequestInit = {}) => {
    const headers = { ...(o.headers as Record<string, string> | undefined) }
    if (jar.size) headers.cookie = [...jar].map(([k, v]) => k + '=' + v).join('; ')
    const r = await nodeFetch(new URL(String(u), BASE).href, { ...o, headers })
    for (const c of r.headers.getSetCookie?.() ?? []) {
      const [kv] = c.split(';'); const i = kv.indexOf('=')
      if (/max-age=0|expires=thu, 01 jan 1970/i.test(c)) jar.delete(kv.slice(0, i)); else jar.set(kv.slice(0, i), kv.slice(i + 1))
    }
    return r
  }) as typeof fetch
  const user = userEvent.setup({ delay: null })
  render(<App />)
  const page = {
    user, reloads,
    type: async (id: string, v: string) => { await user.clear($(id)); if (v) await user.type($(id), v) },
    click: (id: string) => user.click($(id)),
    async signIn(email: string, pw: string, newPw?: string) {
      await until(() => $('lemail'))
      await page.type('lemail', email); await page.type('lpass', pw)
      await page.click('lbtn')
      if (newPw) {
        await until(() => $('pwform'))
        await page.type('pwcur', pw); await page.type('pwnew', newPw); await page.type('pwnew2', newPw)
        await user.click(document.querySelector('#pwform button[type=submit]')!)
      }
      try { await until(() => $('apptitle') && text($('apptitle')) !== '') } catch (e) { throw new Error(`sign-in of ${email} did not finish; the page says: ${text().slice(0, 300)}`) }
      await page.settle()
    },
    // wait for the dashboard's first load, so tearing the page down cannot cut a request in half
    async settle() { if ($('t-dash')) await until(() => document.querySelector('.dash:not(.loading)') && ($('dbody')?.children.length ?? 0) > 0) },
    api: async (path: string, opts: { method?: string; body?: unknown } = {}) => {
      const csrf = (await (await fetch('/api/me')).json().catch(() => ({})))?.csrf ?? ''
      const r = await fetch(path, { method: opts.method ?? (opts.body ? 'POST' : 'GET'), headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: opts.body ? JSON.stringify(opts.body) : undefined })
      return { status: r.status, json: await r.json().catch(() => null) }
    },
    close: async () => { await act(async () => { cleanup() }) },
  }
  return page
}

export async function loggedIn(who: string, newPw?: string) {
  const p = openApp()
  await p.signIn(env['UI_' + who.toUpperCase()]!, PW, newPw)
  return p
}
