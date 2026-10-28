// Browser-level tests: the real page and scripts in jsdom, a real server and database (started by sidequest_agent/tests/test_ui.py).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { open, until, env } = require('./harness');

const PW = env.UI_PASSWORD;
const tabs = page => ['dash', 'ask', 'entry', 'patients', 'settings', 'admin'].filter(t => page.visible('t-' + t));
const asCsv = (...rows) => rows.join('\n') + '\n';
const b64 = s => Buffer.from(s).toString('base64');

async function loggedIn(who, newPw) {
  const p = await open();
  await p.signIn(env['UI_' + who.toUpperCase()], PW, newPw);
  return p;
}
function attach(p, id, name, text) {
  const f = new p.w.File([Buffer.from(text)], name, { type: 'text/csv' });
  Object.defineProperty(p.$(id), 'files', { value: [f], configurable: true });
}
const noErrors = p => assert.deepEqual(p.errors, [], 'no script errors in the page');

test('the page loads from separate files, with no inline script, and asks for sign-in', async () => {
  const p = await open();
  await until(() => p.visible('login'), 'the sign-in form');
  assert.equal(p.d.querySelectorAll('script:not([src])').length, 0);
  assert.ok(p.d.querySelectorAll('script[src^="/static/"]').length >= 12);
  assert.ok(p.d.querySelector('link[rel=stylesheet][href^="/static/styles.css"]'));
  assert.deepEqual(tabs(p), []);                                  // nothing of the app before sign-in
  noErrors(p); p.close();
});

test('static files are versioned, cached for good only under their version, and scripts load only from here', async () => {
  const html = await (await fetch(env.UI_BASE + '/')).text();
  const refs = [...html.matchAll(/(?:src|href)="(\/static\/[\w.]+\?v=[0-9a-f]{12})"/g)].map(m => m[1]);
  assert.ok(refs.length >= 13, 'every script and the stylesheet carry a version: ' + refs.length);
  assert.equal(new Set(refs.map(r => r.split('?v=')[1])).size, 1);
  const r = await fetch(env.UI_BASE + refs[0]);
  assert.equal(r.status, 200);
  assert.match(r.headers.get('content-type'), /javascript|css/);
  assert.equal(r.headers.get('cache-control'), 'public, max-age=31536000, immutable');
  assert.equal((await fetch(env.UI_BASE + '/static/core.js')).headers.get('cache-control'), 'no-cache');     // unversioned: always revalidate
  assert.equal((await fetch(env.UI_BASE + '/')).headers.get('cache-control'), 'no-cache');
  const csp = (await fetch(env.UI_BASE + '/')).headers.get('content-security-policy');
  assert.match(csp, /script-src 'self'(;|$)/);
  assert.doesNotMatch(csp.split(';').find(x => x.includes('script-src')), /unsafe-inline/);
  assert.equal((await fetch(env.UI_BASE + '/static/nope.js')).status, 404);
});

test('a wrong password gives the generic message and no session', async () => {
  const p = await open();
  p.$('lemail').value = env.UI_OWNER; p.$('lpass').value = 'not-the-password-1';
  await p.submit('loginform');
  await until(() => p.text('lerr') !== '', 'the error');
  assert.match(p.text('lerr'), /Invalid email or password/);
  assert.ok(p.visible('login') && !p.visible('usermenu'));
  noErrors(p); p.close();
});

test('each role sees only its tabs, and the owner sees the import card', async () => {
  const expected = { owner: ['dash', 'ask', 'entry', 'patients', 'settings'], admin: ['dash', 'ask', 'entry', 'patients', 'settings'],
                     staff: ['dash', 'entry', 'patients'], root: ['admin'] };
  for (const [who, want] of Object.entries(expected)) {
    const p = await loggedIn(who);
    assert.deepEqual(tabs(p), want, who);
    if (who === 'root') assert.equal(p.text('apptitle'), 'Platform administration');
    else assert.equal(p.text('apptitle'), 'UI Clinic');
    if (who === 'owner' || who === 'admin') {
      await p.click('t-settings');
      await until(() => p.visible('importcard'), 'the import card for ' + who);
      assert.ok(p.visible('teamcard'));
    }
    if (who === 'staff') assert.ok(!p.visible('t-settings'));
    noErrors(p); p.close();
  }
});

test('a temporary password forces a change before anything else is shown', async () => {
  const p = await open();
  p.$('lemail').value = env.UI_TEMP; p.$('lpass').value = PW;
  await p.submit('loginform');
  await until(() => p.$('pwdlg').hasAttribute('open'), 'the forced password dialog');
  assert.ok(p.d.body.classList.contains('noauth'));              // the app stays hidden behind the dialog
  assert.deepEqual(tabs(p), []);
  p.$('pwcur').value = PW; p.$('pwnew').value = p.$('pwnew2').value = 'a-brand-new-passphrase-9';
  await p.submit('pwform');
  await until(() => !p.d.body.classList.contains('noauth'), 'the app after the change');
  assert.ok(tabs(p).includes('dash'));
  await p.settle();
  noErrors(p); p.close();
});

test('signing out returns to the sign-in form and clears the page', async () => {
  const p = await loggedIn('owner');
  assert.equal((await p.api('/api/me')).status, 200);
  await p.click('outbtn');                                         // the page then reloads itself (jsdom cannot navigate)
  await p.sleep(300);
  await until(async () => (await p.api('/api/me')).status === 401, 'the session to be revoked');
  noErrors(p); p.close();
});

test('the dashboard draws its tiles and charts for a seeded clinic', async () => {
  const p = await loggedIn('smile');
  await until(() => p.d.querySelectorAll('.tile').length >= 4, 'the KPI tiles');
  assert.ok(p.d.querySelectorAll('.fig table.dt').length >= 2, 'figures default to the table view');
  p.d.querySelectorAll('.fig .tg').forEach(b => b.click());
  assert.ok(p.d.querySelectorAll('.fig svg').length >= 2, 'charts are drawn as SVG once toggled');
  assert.match(p.text('dmeta'), /as of today/);
  noErrors(p); p.close();
});

test('text from the database is shown as text, never as HTML', async () => {
  const p = await loggedIn('owner');
  const evil = '<img src=x id="pwned" onerror="window.__pwned=1"><b>Evil</b> Person';
  const r = await p.api('/api/commit', { method: 'POST', body: JSON.stringify({ proposal_id: crypto.randomUUID(), kind: 'patient',
    fields: { name: evil, phone: '9876500123', consent_granted: false } }) });
  assert.equal(r.status, 200, JSON.stringify(r.json));
  await p.click('t-patients');
  p.$('pfind').value = 'Evil'; p.$('pfind').dispatchEvent(new p.w.Event('input'));
  await until(() => p.$('pfres').textContent.includes('Evil'), 'the search result');
  assert.ok(p.$('pfres').textContent.includes('<img src=x'));       // visible as characters
  assert.equal(p.d.getElementById('pwned'), null);                  // not parsed into an element
  assert.equal(p.w.__pwned, undefined);
  noErrors(p); p.close();
});

test('import: errors block, the option fixes them, confirm imports, undo removes', async () => {
  const p = await loggedIn('owner');
  await p.click('t-settings');
  await until(() => p.visible('importcard'), 'the import card');
  attach(p, 'imp-patients', 'p.csv', asCsv('external_id,name,phone,consent,consent_date,consent_source', 'P1,Asha Verma,9876500201,granted,2024-03-02,intake_form',
                                            'P2,Ravi Nair,9876500202,granted,,'));
  attach(p, 'imp-treatments', 't.csv', asCsv('external_id,patient_external_id,treatment,status,start_date', 'T1,P1,Teleportation,active,2024-03-02'));
  await p.click('imp-preview');
  await until(() => p.text('imprep') !== '', 'the preview');
  assert.match(p.text('imprep'), /1 error/);
  assert.match(p.text('imprep'), /Teleportation/);
  assert.ok(!p.visible('imp-commit'), 'nothing can be imported while there are errors');
  assert.match(p.text('imprep'), /granted.*without a date and source/);       // consent is never assumed
  p.$('imp-create').checked = true; p.$('imp-create').dispatchEvent(new p.w.Event('change'));
  await p.click('imp-preview');
  await until(() => p.visible('imp-commit'), 'the import button');
  assert.match(p.text('imprep'), /No errors/);
  await p.click('imp-commit');
  await until(() => /2 patients/.test(p.text('imphist')), 'the batch in the history');
  const found = await p.api('/api/patients?q=Ravi');
  assert.equal(found.json.length, 1);
  const undo = [...p.$('imphist').querySelectorAll('button')].find(b => /Undo/.test(b.textContent));
  assert.ok(undo); undo.click();
  await until(() => /undone/.test(p.text('imphist')), 'the batch marked undone');
  assert.equal((await p.api('/api/patients?q=Ravi')).json.length, 0);
  noErrors(p); p.close();
});

test('import from notes: needs the acknowledgement, never fills consent, then previews like a file', async () => {
  const p = await loggedIn('owner');
  await p.click('t-settings');
  await until(() => p.visible('importcard'), 'the import card');
  p.$('imp-notes').value = 'Asha Rao 98765 00001 root canal 10 Sep 2026 paid 1500';
  await p.click('imp-convert');
  assert.match(p.text('imperr'), /Tick the box/);
  assert.ok(!p.visible('impgen'));
  p.$('imp-ack').checked = true;
  await p.click('imp-convert');
  await until(() => p.visible('impgen'), 'the generated tables');
  const row = p.$('impg-patients').value.split('\n')[1].split(',');
  assert.equal(row[1], 'Asha Rao');
  assert.deepEqual(row.slice(6, 9), ['', '', '']);                 // consent, consent_date, consent_source stay blank
  await p.click('imp-preview');
  await until(() => p.visible('imp-commit'), 'a committable preview');
  assert.match(p.text('imprep'), /1 unknown/);
  noErrors(p); p.close();
});

test('a staff member can open the new-entry form and search for a patient', async () => {
  const p = await loggedIn('staff');
  await p.click('t-entry');
  assert.ok(p.$('s-entry').classList.contains('on'));
  await p.click('t-patients');
  p.$('pfind').value = 'zzzz-nobody'; p.$('pfind').dispatchEvent(new p.w.Event('input'));
  await until(() => p.text('pfres') !== '', 'the empty result message');
  noErrors(p); p.close();
});

test('the platform admin console shows master data and no clinic data', async () => {
  const p = await loggedIn('root');
  await until(() => p.text('adminbody').includes('Clinics'), 'the admin console');
  assert.match(p.text('adminbody'), /Onboard a clinic/);
  assert.doesNotMatch(p.text('adminbody'), /Olive Owner|patients/i);
  assert.equal((await p.api('/api/dashboard')).status, 403);
  noErrors(p); p.close();
});

test('every script file is referenced by the page and nothing else is', () => {
  const html = fs.readFileSync(__dirname + '/../static/index.html', 'utf8');
  const loaded = [...html.matchAll(/<script src="\/static\/([\w.]+)"/g)].map(m => m[1]).sort();
  const onDisk = fs.readdirSync(__dirname + '/../static').filter(f => f.endsWith('.js')).sort();
  assert.deepEqual(loaded, onDisk);
});
