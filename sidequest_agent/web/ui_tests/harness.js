// Opens the real page in jsdom against a running server, with a cookie jar and a fetch that carries it.
const { JSDOM, VirtualConsole } = require('jsdom');

const BASE = process.env.UI_BASE;
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function until(fn, what, ms = 8000) {
  const t0 = Date.now();
  for (;;) {
    let v; try { v = await fn(); } catch { v = false; }
    if (v) return v;
    if (Date.now() - t0 > ms) throw new Error('timed out waiting for ' + what);
    await sleep(25);
  }
}

async function open() {
  const errors = [], jar = new Map();
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', e => { if (!/Not implemented: navigation/.test(e.message)) console.error(e.message) });   // reload() cannot navigate here
  const dom = await JSDOM.fromURL(BASE + '/', {
    virtualConsole,
    runScripts: 'dangerously', resources: 'usable', pretendToBeVisual: true,
    beforeParse(w) {
      w.Element.prototype.scrollIntoView = () => {};
      w.confirm = () => true;
      w.TextEncoder = TextEncoder;
      Object.defineProperty(w.HTMLElement.prototype, 'clientWidth', { get() { return 900 } });   // jsdom has no layout
      w.fetch = async (u, o = {}) => {
        const h = { ...(o.headers || {}) };
        if (jar.size) h.cookie = [...jar].map(([k, v]) => k + '=' + v).join('; ');
        const r = await fetch(new URL(u, BASE).href, { ...o, headers: h });
        for (const c of (r.headers.getSetCookie ? r.headers.getSetCookie() : [])) {
          const [kv] = c.split(';'); const i = kv.indexOf('=');
          if (/max-age=0|expires=thu, 01 jan 1970/i.test(c)) jar.delete(kv.slice(0, i)); else jar.set(kv.slice(0, i), kv.slice(i + 1));
        }
        return r;
      };
      w.addEventListener('error', e => errors.push(String(e.error && e.error.stack || e.message)));
    },
  });
  const w = dom.window, d = w.document, $ = id => d.getElementById(id);
  await new Promise(r => d.readyState === 'complete' ? r() : w.addEventListener('load', r));
  const page = {
    w, d, $, errors, jar, sleep,
    visible: id => !$(id).classList.contains('hidden'),
    text: id => $(id).textContent.replace(/\s+/g, ' ').trim(),
    until,
    click: async id => { $(id).click(); await sleep(50) },
    submit: async id => { $(id).dispatchEvent(new w.Event('submit', { cancelable: true })); await sleep(50) },
    async signIn(email, pw, newPw) {
      $('lemail').value = email; $('lpass').value = pw;
      await page.submit('loginform');
      if (newPw) {
        await until(() => page.visible('pwdlg') || $('pwdlg').hasAttribute('open'), 'the password dialog');
        $('pwcur').value = pw; $('pwnew').value = $('pwnew2').value = newPw;
        await page.submit('pwform');
      }
      await until(() => $('whoami').textContent !== '', 'the signed-in page');
      await page.settle();
    },
    // wait for the page's own first load (the dashboard) to finish, so closing the window cannot cut a request in half
    async settle() {
      if (w.eval("typeof can==='function'&&can('dashboard.view')")) await until(() => !$('dash').classList.contains('loading') && $('dbody').children.length > 0, 'the dashboard load');
    },
    api: async (path, opts = {}) => {
      const r = await w.fetch(path, { ...opts, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': w.eval('CSRF') || '', ...(opts.headers || {}) } });
      return { status: r.status, json: await r.json().catch(() => null) };
    },
    close: () => w.close(),
  };
  return page;
}

module.exports = { open, until, sleep, BASE, env: process.env };
