// Walks every page of the Hermes dashboard THROUGH the Pixin gate, in a real browser (Playwright).
// Usage: node tests/dashboard_pages.js <hostname> <port> <username> <password>
// The hostname must be the one in HERMES_DASHBOARD_PUBLIC_URL; it is mapped to 127.0.0.1 inside the browser only.
// Prints one line per page and exits non-zero if the dashboard is broken in a way the filter should not cause:
//   - the login does not work, or the front page does not render;
//   - a page throws an uncaught error (the chat page is allowed to, it needs a WebSocket the gate refuses);
//   - any call comes back 5xx;
//   - any call that is on the never-allowed list comes back 200.
const { chromium } = require('playwright');

const [hostname, port, username, password] = process.argv.slice(2);
const origin = 'http://' + hostname + ':' + port;
const PAGES = ['/sessions', '/analytics', '/models', '/logs', '/cron', '/skills', '/plugins', '/mcp', '/pairing',
  '/channels', '/webhooks', '/system', '/profiles', '/config', '/env', '/files', '/chat', '/docs'];
const NEVER_200 = [/^\/api\/env/, /^\/api\/config\/raw/, /^\/api\/files/, /^\/api\/fs\//, /^\/api\/ops\//,
  /^\/api\/credentials/, /^\/api\/mcp\//, /^\/api\/providers/, /^\/api\/pty/, /^\/api\/ws/, /^\/api\/console/];

(async () => {
  const browser = await chromium.launch({ args: ['--host-resolver-rules=MAP ' + hostname + ' 127.0.0.1'] });
  const ctx = await browser.newContext();
  const fails = [];

  // Log in from INSIDE the page: only the browser honours the host-name mapping (Node's own HTTP client does not).
  const page = await ctx.newPage();
  await page.goto(origin + '/auth/login', { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => {});
  const login = await page.evaluate(async (creds) => {
    let list = [];
    try {
      const pj = await (await fetch('/api/auth/providers')).json();
      list = Array.isArray(pj) ? pj : (pj.providers || []);
    } catch (e) { /* fall back to the default id */ }
    const provider = (list[0] || {}).id || (list[0] || {}).name || 'basic';
    const r = await fetch('/auth/password-login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, username: creds.u, password: creds.p, next: '' }) });
    return { status: r.status, provider };
  }, { u: username, p: password });
  console.log('login via the gate: HTTP ' + login.status + ' (provider ' + login.provider + ')');
  if (login.status !== 200) { console.log('FAIL login'); process.exit(1); }

  let errors = [], calls = [];
  page.on('pageerror', e => errors.push(String(e.message).slice(0, 120)));
  page.on('response', r => {
    try {
      const u = new URL(r.url());
      if (u.pathname.startsWith('/api/') || u.pathname.startsWith('/auth/')) calls.push({ path: u.pathname, status: r.status() });
    } catch (e) { /* ignore */ }
  });

  async function visit(path, mustRender) {
    errors = []; calls = [];
    try { await page.goto(origin + path, { waitUntil: 'networkidle', timeout: 30000 }); }
    catch (e) { /* networkidle can time out on pages that poll; carry on */ }
    await page.waitForTimeout(800);
    const textLen = await page.evaluate(() => (document.body ? document.body.innerText.trim().length : 0));
    const blocked = [...new Set(calls.filter(c => c.status === 403).map(c => c.path))];
    const ok = calls.filter(c => c.status >= 200 && c.status < 400).length;
    const bad5 = calls.filter(c => c.status >= 500);
    const leaked = calls.filter(c => c.status === 200 && NEVER_200.some(rx => rx.test(c.path)));
    const line = (path === '/' ? '/ (front page)' : path).padEnd(16) +
      (textLen > 40 ? 'renders' : 'BLANK').padEnd(9) + ('ok=' + ok).padEnd(7) +
      (blocked.length ? 'blocked: ' + blocked.join(', ') : 'nothing blocked') +
      (errors.length ? '  | page errors: ' + errors.length : '');
    console.log('  ' + line);
    if (mustRender && textLen <= 40) fails.push(path + ' is blank');
    if (bad5.length) fails.push(path + ' got 5xx: ' + bad5.map(c => c.path).join(', '));
    if (leaked.length) fails.push(path + ' got 200 on a never-allowed call: ' + leaked.map(c => c.path).join(', '));
    if (errors.length && path !== '/chat') fails.push(path + ' threw: ' + errors[0]);
  }

  await visit('/', true);
  for (const p of PAGES) await visit(p, p !== '/chat');
  await browser.close();
  if (fails.length) { fails.forEach(f => console.log('FAIL ' + f)); process.exit(1); }
  console.log('all pages checked');
})().catch(e => { console.log('FAIL script error: ' + e.message); process.exit(1); });
