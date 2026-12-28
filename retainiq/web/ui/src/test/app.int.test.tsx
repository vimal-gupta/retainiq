// Browser-level tests of the React UI against a real server and database. Skipped unless UI_BASE is set (retainiq/tests/test_ui.py sets it).
import { describe, expect, it, vi } from 'vitest'
import { createHmac } from 'node:crypto'
import { fireEvent } from '@testing-library/react'
import { $, PW, env, loggedIn, openApp, tabs, text, until } from './harness'

const asCsv = (...rows: string[]) => rows.join('\n') + '\n'
const csv = (name: string, body: string) => new File([body], name, { type: 'text/csv' })

describe.skipIf(!process.env.UI_BASE)('the UI against a real server', () => {
  it('asks for sign-in and shows nothing of the app before it', async () => {
    const p = openApp()
    await until(() => $('login'))
    expect(tabs()).toEqual([])
    expect(document.querySelectorAll('script:not([src])').length).toBe(0)
    await p.close()
  })

  it('a wrong password gives the generic message and no session', async () => {
    const p = openApp()
    await until(() => $('lemail'))
    await p.type('lemail', env.UI_OWNER!); await p.type('lpass', 'not-the-password-1'); await p.click('lbtn')
    await until(() => /Invalid email or password/.test(text()))
    expect($('login')).toBeTruthy(); expect($('usermenu')).toBeNull()
    await p.close()
  })

  it('each role sees only its tabs, and the owner sees the import and team cards', async () => {
    const expected: Record<string, string[]> = {
      owner: ['dash', 'inbox', 'outreach', 'ask', 'entry', 'patients', 'settings'], admin: ['dash', 'inbox', 'outreach', 'ask', 'entry', 'patients', 'settings'],
      staff: ['dash', 'inbox', 'outreach', 'entry', 'patients'], root: [],
    }
    for (const [who, want] of Object.entries(expected)) {
      const p = await loggedIn(who)
      expect(tabs(), who).toEqual(want)
      if (who === 'root') expect($('s-admin')).toBeTruthy()           // one section: no tab row, the console is the page
      expect(text($('apptitle'))).toBe(who === 'root' ? 'Platform administration' : 'UI Clinic')
      if (who === 'owner' || who === 'admin') {
        await p.click('t-settings')
        await until(() => $('importcard'))
        expect($('teamcard')).toBeTruthy()
      }
      await p.close()
    }
  })

  it('settings groups its cards, offers a jump link to each, and long explanations stay closed', async () => {
    const p = await loggedIn('owner')
    await p.click('t-settings')
    await until(() => $('importcard'))
    const nav = document.querySelector('nav[aria-label="Settings sections"]')!
    const jumps = [...nav.querySelectorAll('button')].map((b) => b.textContent)
    expect(jumps).toEqual(['Treatments', 'Providers', 'WhatsApp', 'Assistant', 'Team', 'Import'])
    expect([...document.querySelectorAll('#sp section[aria-label] > h2')].map((h) => h.textContent)).toEqual(['Clinic', 'Messaging', 'People', 'Data'])
    expect([...document.querySelectorAll('#sp details')].filter((d) => /How this works/.test(d.querySelector('summary')?.textContent ?? '')).every((d) => !(d as HTMLDetailsElement).open)).toBe(true)
    await p.close()
  })

  it('a temporary password forces a change before anything else is shown', async () => {
    const p = openApp()
    await until(() => $('lemail'))
    await p.type('lemail', env.UI_TEMP!); await p.type('lpass', PW); await p.click('lbtn')
    await until(() => $('pwform'))
    expect(tabs()).toEqual([])                                           // the app stays hidden behind the dialog
    await p.type('pwcur', PW); await p.type('pwnew', 'a-brand-new-passphrase-9'); await p.type('pwnew2', 'a-brand-new-passphrase-9')
    await p.user.click(document.querySelector('#pwform button[type=submit]')!)
    await until(() => tabs().includes('dash'))
    await p.settle()
    await p.close()
  })

  it('signing out ends the session on the server', async () => {
    const p = await loggedIn('owner')
    expect((await p.api('/api/me')).status).toBe(200)
    await p.click('profilebtn'); await p.click('outbtn')
    await until(() => p.reloads.length > 0)                              // the page reloads itself so no data survives in memory
    await until(async () => (await p.api('/api/me')).status === 401)
    await p.close()
  })

  it('the dashboard draws its tiles, defaults figures to tables and draws SVG once toggled', async () => {
    const p = await loggedIn('smile')
    await until(() => document.querySelectorAll('.tile').length >= 4)
    expect(document.querySelectorAll('.fig table.dt').length).toBeGreaterThanOrEqual(2)
    document.querySelectorAll<HTMLElement>('.fig .tg').forEach((b) => fireEvent.click(b))
    await until(() => document.querySelectorAll('.fig svg').length >= 2)
    expect(text($('dmeta'))).toMatch(/as of today/)
    expect(text($('dash'))).toMatch(/Monthly retention/)
    expect(text($('dash'))).toMatch(/Recovered revenue/)
    expect(text($('overview'))).toMatch(/Messaging queue/)
    await p.close()
  })

  it('staff see today\'s work only; revenue and retention reach the owner and nobody else', async () => {
    const staff = await loggedIn('staff')
    await until(() => /Messaging queue/.test(text($('overview'))))
    expect(text($('dash'))).not.toMatch(/Today's work/)
    expect(text($('dash'))).not.toMatch(/Monthly retention|Recovered revenue|Revenue per month|Retention analytics|High-value patients/)
    const d = (await staff.api('/api/dashboard')).json as Record<string, unknown>
    expect(d.business).toBe(false)
    expect(['retention', 'recovered', 'monthly', 'lapse_by_value', 'attention', 'feedback', 'lead_funnel'].filter((k) => k in d)).toEqual([])
    await staff.close()
    const owner = await loggedIn('owner')
    await until(() => /Monthly retention/.test(text($('dash'))))
    expect(text($('dash'))).toMatch(/Recovered revenue/)
    expect(((await owner.api('/api/dashboard')).json as Record<string, unknown>).business).toBe(true)
    await owner.close()
  })

  it('text from the database is shown as text, never as HTML', async () => {
    const p = await loggedIn('owner')
    const evil = '<img src=x id="pwned" onerror="window.__pwned=1"><b>Evil</b> Person'
    const r = await p.api('/api/commit', { body: { proposal_id: crypto.randomUUID(), kind: 'patient', fields: { name: evil, phone: '9876500123', consent_granted: false } } })
    expect(r.status, JSON.stringify(r.json)).toBe(200)
    await p.click('t-patients')
    await p.type('pfind', 'Evil')
    await until(() => text($('pfres')).includes('Evil'))
    expect(text($('pfres'))).toContain('<img src=x')                     // visible as characters
    expect(document.getElementById('pwned')).toBeNull()                  // not parsed into an element
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    await p.close()
  })

  it('import: errors block, the option fixes them, confirm imports, undo removes', async () => {
    const p = await loggedIn('owner')
    await p.click('t-settings')
    await until(() => $('importcard'))
    await p.user.upload($('imp-patients'), csv('p.csv', asCsv('external_id,name,phone,consent,consent_date,consent_source',
      'P1,Asha Verma,9876500201,granted,2024-03-02,intake_form', 'P2,Ravi Nair,9876500202,granted,,')))
    await p.user.upload($('imp-treatments'), csv('t.csv', asCsv('external_id,patient_external_id,treatment,status,start_date', 'T1,P1,Teleportation,active,2024-03-02')))
    await p.click('imp-preview')
    await until(() => text($('imprep')) !== '')
    expect(text($('imprep'))).toMatch(/1 error/)
    expect(text($('imprep'))).toMatch(/Teleportation/)
    expect(($('imp-commit') as HTMLElement).hidden).toBe(true)           // nothing can be imported while there are errors
    expect(text($('imprep'))).toMatch(/granted.*without a date and source/)   // consent is never assumed
    await p.click('imp-create')
    await p.click('imp-preview')
    await until(() => !$('imp-commit').hidden)
    expect(text($('imprep'))).toMatch(/No errors/)
    await p.click('imp-commit')
    await until(() => /2 patients/.test(text($('imphist'))))
    expect((await p.api('/api/patients?q=Ravi')).json).toHaveLength(1)
    const undo = [...$('imphist').querySelectorAll('button')].find((b) => /Undo/.test(b.textContent ?? ''))!
    expect(undo).toBeTruthy()
    // Undo asks in the page (a dialog), not with window.confirm
    await p.user.click(undo)
    const yes = () => [...document.querySelectorAll('dialog[open] button')].find((b) => /^(Undo|Confirm|Yes)/i.test(b.textContent ?? ''))!
    await until(yes)
    await p.user.click(yes())
    await until(() => /undone/.test(text($('imphist'))))
    expect((await p.api('/api/patients?q=Ravi')).json).toHaveLength(0)
    await p.close()
  })

  it('import from notes: needs the acknowledgement, never fills consent, then previews like a file', async () => {
    const p = await loggedIn('owner')
    await p.click('t-settings')
    await until(() => $('importcard'))
    await p.type('imp-notes', 'Asha Rao 98765 00001 root canal 10 Sep 2026 paid 1500')
    await p.click('imp-convert')
    expect(text($('imperr'))).toMatch(/Tick the box/)
    expect(($('impgen') as HTMLElement).hidden).toBe(true)
    await p.click('imp-ack')
    await p.click('imp-convert')
    await until(() => !$('impgen').hidden)
    const row = ($('impg-patients') as HTMLTextAreaElement).value.split('\n')[1].split(',')
    expect(row[1]).toBe('Asha Rao')
    expect(row.slice(6, 9)).toEqual(['', '', ''])                        // consent, consent_date, consent_source stay blank
    await p.click('imp-preview')
    await until(() => !$('imp-commit').hidden)
    expect(text($('imprep'))).toMatch(/1 unknown/)
    await p.close()
  })

  it('a staff member can open the new-entry form and search for a patient', async () => {
    const p = await loggedIn('staff')
    await p.click('t-entry')
    expect($('s-entry').hidden).toBe(false)
    await p.click('t-patients')
    await p.type('pfind', 'zzzz-nobody')
    await until(() => text($('pfres')) !== '')
    await p.close()
  })

  it('the platform admin console shows master data and aggregates, never a clinic\'s people', async () => {
    const p = await loggedIn('root')
    await until(() => text($('s-admin')).includes('Platform control'))
    await p.click('psec-master-data')
    await until(() => text($('adminbody')).includes('Clinics'))
    expect(text($('adminbody'))).toMatch(/Onboard a clinic/)
    expect(text($('s-admin'))).not.toMatch(/Olive Owner/)
    expect((await p.api('/api/dashboard')).status).toBe(403)
    await p.close()
  })

  it('the platform panel: set a plan, create an invoice, record a failed payment; counts only', async () => {
    const p = await loggedIn('root')
    await until(() => text($('s-admin')).includes('Platform control'))
    expect(text($('s-admin'))).toMatch(/Active tenants/)
    const row = () => [...document.querySelectorAll('#tenanttable tbody tr')].find((r) => /UI Clinic/.test(r.textContent ?? ''))!
    await until(() => document.querySelector('#tenanttable') && row())
    expect(row().textContent).toMatch(/No plan/)
    await p.user.click([...row().querySelectorAll('button')].find((b) => /Set plan/.test(b.getAttribute('aria-label') ?? ''))!)
    await until(() => $('planform'))
    await until(() => [...($('planpick') as HTMLSelectElement).options].some((o) => o.value === 'pro'))          // the plan list loads after the page
    await p.user.selectOptions($('planpick'), 'pro')
    await p.user.click(document.querySelector('#planform button[type=submit]')!)
    await until(() => /Pro/.test(row().textContent ?? '') && !/No plan/.test(row().textContent ?? ''))
    await p.click('psec-billing')
    await until(() => $('invcreate') && ([...($('invclinic') as HTMLSelectElement).options].some((o) => /UI Clinic/.test(o.text))))
    await p.user.selectOptions($('invclinic'), [...($('invclinic') as HTMLSelectElement).options].find((o) => /UI Clinic/.test(o.text))!.value)
    await p.type('invperiod', '2026-08'); await p.type('invdue', '2026-09-01')
    await p.click('invcreate')
    const inv = () => [...document.querySelectorAll('#invoicetable tbody tr')].find((r) => /UI Clinic/.test(r.textContent ?? ''))!
    await until(() => inv())
    expect(inv().textContent).toMatch(/Overdue/)
    await p.user.click([...inv().querySelectorAll('button')].find((b) => /Record payment/.test(b.textContent ?? ''))!)
    await until(() => $('payform'))
    await p.user.selectOptions($('paystatus'), 'failed')
    await p.type('paynote', 'card declined')
    await p.user.click(document.querySelector('#payform button[type=submit]')!)
    await until(() => /card declined/.test(text($('failedlist') ?? document.body)))
    expect(text($('failedlist'))).toMatch(/UI Clinic/)
    expect(text($('s-admin'))).not.toMatch(/Olive Owner|Secret/)
    await p.close()
  })
  it('the entry form saves a new patient after a review step, and the profile shows them with consent not recorded', async () => {
    const p = await loggedIn('owner')
    await p.click('t-entry')
    await p.user.selectOptions($('kind'), 'patient')
    await p.type('np-name', 'Nila Entry'); await p.type('np-phone', '9876500777')
    await p.click('review')
    await until(() => /Nila Entry/.test(text($('summary'))))
    expect(text($('summary'))).toMatch(/Not recorded/)                  // consent is never assumed
    await p.click('save')
    await until(() => /Nila Entry/.test(text($('donemsg'))))
    expect((await p.api('/api/patients?q=Nila')).json).toHaveLength(1)
    await p.click('t-patients')
    await p.type('pfind', 'Nila')
    await until(() => text($('pfres')).includes('Nila Entry'))
    await p.user.click($('pfres').querySelector('button')!)
    await until(() => /Consent:/.test(text($('s-patients'))))
    expect(text($('s-patients'))).toMatch(/Do not send reminders or offers without consent/)
    await p.close()
  })

  it('the entry form refuses an incomplete entry with inline errors and saves nothing', async () => {
    const p = await loggedIn('owner')
    await p.click('t-entry')
    await p.click('review')
    await until(() => /required|choose a patient/.test(text($('s-entry'))))
    expect($('summary').children.length).toBe(0)
    await p.close()
  })
  it('an admin adds a provider in Settings and the booking form then offers them; staff cannot manage providers', async () => {
    const p = await loggedIn('owner')
    await p.click('t-settings')
    await until(() => $('provcard'))
    await p.type('provname', 'Dr Test Provider')
    await p.click('addprov')
    await until(() => /Dr Test Provider/.test(text($('provlist'))))
    expect(text($('provlist'))).toMatch(/Mon–Fri 09:00–17:00/)
    await p.click('t-entry')
    await until(() => $('f-provider_id'))
    expect([...($('f-provider_id') as HTMLSelectElement).options].map((o) => o.text)).toContain('Dr Test Provider')
    expect(($('f-duration_minutes') as HTMLSelectElement).disabled).toBe(true)          // a length needs a provider
    await p.close()
    const s = await loggedIn('staff')
    expect($('t-settings')).toBeNull()
    expect((await s.api('/api/providers?all=true')).status).toBe(403)
    await s.close()
  })
  it('WhatsApp: connect a number, receive a message from a stranger as plain text, reply from the inbox', async () => {
    const p = await loggedIn('owner')
    await p.click('t-settings')
    await until(() => $('wacard'))
    await p.type('wa-pnid', '109876543210'); await p.type('wa-waba', '200000000001'); await p.type('wa-token', 'EAAB-ui-test-token-0123456789-abcdef')
    await p.click('wa-connect')
    await until(() => /Connected/.test(text($('wacard'))))
    expect(text($('wacard'))).not.toMatch(/EAAB-ui-test-token/)                                   // the token is never shown back
    const evil = '<img src=x id="pwned2" onerror="window.__pwned2=1"> do you do implants?'
    const body = JSON.stringify({ object: 'whatsapp_business_account', entry: [{ id: '1', changes: [{ field: 'messages', value: {
      messaging_product: 'whatsapp', metadata: { phone_number_id: '109876543210' }, contacts: [{ wa_id: '919000012345', profile: { name: 'Pia Prospect' } }],
      messages: [{ from: '919000012345', id: 'wamid.UI1', timestamp: String(Math.floor(Date.now() / 1000)), type: 'text', text: { body: evil } }] } }] }] })
    const sig = 'sha256=' + createHmac('sha256', 'ui-test-secret').update(body).digest('hex')
    expect((await fetch('/api/webhooks/whatsapp', { method: 'POST', body, headers: { 'Content-Type': 'application/json', 'X-Hub-Signature-256': sig } })).status).toBe(200)
    expect((await fetch('/api/webhooks/whatsapp', { method: 'POST', body, headers: { 'Content-Type': 'application/json', 'X-Hub-Signature-256': 'sha256=bad' } })).status).toBe(403)
    await p.click('t-inbox')
    await until(() => /Pia Prospect/.test(text($('inboxitems'))))
    expect(text($('inboxitems'))).toMatch(/New enquiry/); expect(text($('inboxitems'))).toContain('<img src=x')      // visible as characters
    expect(document.getElementById('pwned2')).toBeNull()
    await p.user.click($('inboxitems').querySelector('button.convo')!)
    await until(() => /do you do implants/.test(text($('threadlog'))))
    await p.type('replytext', 'Yes, we do implants.')
    await p.click('replysend')
    await until(() => /Yes, we do implants\./.test(text($('threadlog'))) && /Sent/.test(text($('threadlog'))))
    expect((await p.api('/api/inbox')).json[0].needs_reply).toBe(false)
    await p.close()
  })
  it('outreach: register a template, build a recall sequence, review the due message and send it', async () => {
    const p = await loggedIn('owner')
    // a lapsed patient who agreed to be contacted, through the normal write path
    const pat = await p.api('/api/commit', { body: { proposal_id: crypto.randomUUID(), kind: 'patient', fields: { name: 'Ria Recall', phone: '9876511111', consent_granted: true } } })
    expect(pat.status, JSON.stringify(pat.json)).toBe(200)
    const tid = (await p.api('/api/treatments')).json.treatments[0].id
    const visit = await p.api('/api/commit', { body: { proposal_id: crypto.randomUUID(), kind: 'visit', fields: { patient_id: pat.json.entity_id, date: '2025-12-01', time: '10:00', treatment_id: tid, new_treatment: true } } })
    expect(visit.status, JSON.stringify(visit.json)).toBe(200)
    await p.click('t-settings'); await until(() => $('wacard'))
    await p.type('wa-pnid', '109876543299'); await p.type('wa-waba', '200000000077'); await p.type('wa-token', 'EAAB-outreach-test-token-0123456789-abcdef')
    await p.click('wa-connect'); await until(() => /Connected/.test(text($('wacard'))))
    await p.click('t-outreach'); await p.click('osec-templates')
    await until(() => $('tplform'))
    await p.type('tpl-name', 'recall_6_months'); await p.type('tpl-label', 'Six-month recall'); fireEvent.change($('tpl-preview'), { target: { value: 'Hi {{1}}, it has been a while. Reply to book a check-up at {{2}}.' } })      // user.type treats { as a key
    await p.user.click([...document.querySelectorAll('#tplform label.check')].find((l) => /first name/.test(l.textContent ?? ''))!.querySelector('input')!)
    await p.user.click([...document.querySelectorAll('#tplform label.check')].find((l) => /Clinic name/.test(l.textContent ?? ''))!.querySelector('input')!)
    await p.click('tpl-add'); await until(() => /Six-month recall/.test(text($('templatelist'))))
    await p.click('osec-sequences'); await until(() => !($('newseq') as HTMLButtonElement)?.disabled)
    await p.click('newseq'); await until(() => $('seqform'))
    await p.type('seq-name', 'Six-month recall')
    await p.user.click($('seq-save')); await until(() => /Six-month recall/.test(text($('seqlist'))))
    await p.user.click([...$('seqlist').querySelectorAll('button')].find((b) => /Turn on/.test(b.textContent ?? ''))!)
    await until(() => /On/.test(text($('seqlist'))) && /Turn off/.test(text($('seqlist'))))
    await p.click('osec-to-send')
    await until(() => /Ria Recall/.test(text($('queuelist'))))
    expect(text($('queuelist'))).toContain('Hi Ria, it has been a while. Reply to book a check-up at UI Clinic.')
    await p.user.click([...$('queuelist').querySelectorAll('button')].find((b) => /^Send$/.test(b.textContent ?? ''))!)
    await until(() => !/Ria Recall/.test(text($('s-outreach'))) || /Nothing is waiting/.test(text($('s-outreach'))))
    expect((await p.api('/api/outreach/queue')).json.items).toEqual([])
    await p.close()
  })

  it('review toolkit: says what is missing, then shows the code and invitation to copy and print', async () => {
    const p = await loggedIn('owner')
    await p.click('t-outreach'); await p.click('osec-review-toolkit')
    await until(() => /Add your review link under Templates/.test(text($('s-outreach'))))
    expect($('toolkit-qr')).toBeNull()
    expect((await p.api('/api/outreach/review-link', { body: { url: 'https://g.page/r/ui-clinic/review' } })).status).toBe(200)
    await p.click('osec-to-send'); await p.click('osec-review-toolkit')
    await until(() => $('toolkit-qr'))
    expect($('toolkit-qr').getAttribute('src')).toMatch(/^data:image\/svg\+xml;base64,/)
    expect($('toolkit-png').getAttribute('download')).toBe('review-qr.png')
    expect($('toolkit-open').getAttribute('href')).toBe('https://g.page/r/ui-clinic/review')
    await p.click('toolkit-copy')
    await until(() => /Invitation copied/.test(text()))
    expect(await navigator.clipboard.readText()).toMatch(/honest feedback.*ui-clinic/)
    const print = vi.spyOn(window, 'print').mockImplementation(() => {})
    await p.click('toolkit-print'); await until(() => print.mock.calls.length === 1)
    const sheet = document.querySelector('body > .printsheet')!
    expect(sheet.textContent).toContain('UI Clinic')
    expect(sheet.querySelector('img')).toBeTruthy()
    await p.click('t-dash')
    expect(document.querySelector('.printsheet')).toBeNull()          // printing another tab must not print the sheet
    print.mockRestore()
    await p.close()
  })

  it('sign-ups: a public request is approved in the console and hands back a temporary password', async () => {
    const sent = await fetch(env.UI_BASE + '/reputation/request', { method: 'POST', body: new URLSearchParams({ clinic: 'Glow Skin Clinic', city: 'Pune', contact: 'Dr Meera', email: 'meera@ui.test' }) })
    expect(sent.status).toBe(200)
    const p = await loggedIn('root')
    await p.click('psec-sign-ups')
    await until(() => /Glow Skin Clinic/.test(text($('signups'))))
    expect(text($('signups'))).toContain('meera@ui.test')
    await p.user.click([...$('signups').querySelectorAll('button')].find((b) => b.textContent === 'Approve')!)
    await until(() => /temporary password/i.test(text()))
    await until(() => /No requests waiting/.test(text($('signups'))))
    await p.close()
  })
})
