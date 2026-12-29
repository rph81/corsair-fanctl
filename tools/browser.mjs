/* Drives a headless Chrome for the page tests, without any package.
 * Shared by corsair-fanctl and proxmox-rackdash. Needs Node 22 or newer. */
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export const pause = (ms) => new Promise((done) => setTimeout(done, ms));

export function findChrome() {
  const names = [process.env.CHROME, '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'];
  return names.find((name) => name && existsSync(name)) || null;
}

export async function launch(chrome = findChrome()) {
  const profile = mkdtempSync(join(tmpdir(), 'pagetest-'));
  const child = spawn(chrome, ['--headless=new', `--user-data-dir=${profile}`, '--no-first-run', '--hide-scrollbars', '--remote-debugging-port=0',
    ...(process.env.CI ? ['--no-sandbox'] : []), 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  process.on('exit', () => child.kill());
  const address = await new Promise((done, fail) => {
    let text = '';
    const late = setTimeout(() => fail(new Error('Chrome did not start')), 20000);
    child.stderr.on('data', (part) => { text += part; const m = text.match(/ws:\/\/\S+/); if (m) { clearTimeout(late); done(m[0]); } });
    child.on('exit', () => fail(new Error('Chrome ended: ' + text.slice(-300))));
  });
  const socket = new WebSocket(address), waiting = new Map(), sessions = new Map();
  await new Promise((done) => { socket.onopen = done; });
  let id = 0;
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) { const { done, fail } = waiting.get(message.id); waiting.delete(message.id); message.error ? fail(new Error(message.error.message)) : done(message.result); } else sessions.get(message.sessionId)?.(message);
  };
  const send = (method, params = {}, sessionId) => new Promise((done, fail) => { waiting.set(++id, { done, fail }); socket.send(JSON.stringify({ id, method, params, sessionId })); });

  /** A tab of its own, with its own cookies. */
  async function page({ width = 1280, height = 800, dark = true, touch = false } = {}) {
    const { browserContextId } = await send('Target.createBrowserContext');
    const { targetId } = await send('Target.createTarget', { url: 'about:blank', browserContextId });
    const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
    const problems = [], q = (method, params) => send(method, params, sessionId);
    sessions.set(sessionId, ({ method, params }) => {
      if (method === 'Runtime.exceptionThrown') problems.push(params.exceptionDetails.exception?.description || params.exceptionDetails.text);
      if (method === 'Log.entryAdded' && params.entry.level === 'error') problems.push(`${params.entry.text} ${params.entry.url || ''}`);
      if (method === 'Runtime.consoleAPICalled' && params.type === 'error') problems.push(params.args.map((a) => a.value ?? a.description).join(' '));
    });
    await Promise.all([q('Runtime.enable'), q('Page.enable'), q('Log.enable'), q('Security.enable')]);
    await q('Security.setIgnoreCertificateErrors', { ignore: true });
    // Tabs behind another one are otherwise slowed down and not told about a new size.
    await q('Emulation.setFocusEmulationEnabled', { enabled: true });
    const size = (w, h, mobile = touch) => Promise.all([
      q('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile }), q('Emulation.setTouchEmulationEnabled', { enabled: mobile })]);
    await size(width, height);
    const scheme = (isDark) => q('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: isDark ? 'dark' : 'light' }] });
    await scheme(dark);
    const run = async (code) => {
      const text = typeof code === 'function' ? `(${code})()` : code;
      const { result, exceptionDetails } = await q('Runtime.evaluate', { expression: text, awaitPromise: true, returnByValue: true });
      if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
      return result.value;
    };
    const until = async (code, what = String(code), limit = 8000) => {
      for (const end = Date.now() + limit; Date.now() < end; await pause(60)) { const value = await run(code).catch(() => null); if (value) return value; }
      throw new Error(`Waited in vain for: ${what}`);
    };
    const spot = (selector, dx = 0.5, dy = 0.5) => run(`(()=>{const e=document.querySelector(${JSON.stringify(selector)});if(!e)throw new Error('not found: '+${JSON.stringify(selector)});e.scrollIntoView({block:'nearest'});const r=e.getBoundingClientRect();return [r.x+r.width*${dx},r.y+r.height*${dy}]})()`);
    const mouse = (type, [x, y], buttons = 0) => q('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' && !buttons ? 'none' : 'left', buttons, clickCount: 1 });
    return {
      problems, run, until, size, scheme, spot,
      open: async (url) => { await q('Page.navigate', { url }); await until(() => document.readyState === 'complete', 'the page'); },
      click: async (selector) => { const at = await spot(selector); await mouse('mouseMoved', at); await mouse('mousePressed', at, 1); await mouse('mouseReleased', at); await pause(60); },
      point: async (selector, dx, dy) => { await mouse('mouseMoved', await spot(selector, dx, dy)); await pause(60); },
      drag: async (from, to) => {
        await mouse('mouseMoved', from); await mouse('mousePressed', from, 1);
        for (let i = 1; i <= 6; i++) await mouse('mouseMoved', [from[0] + (to[0] - from[0]) * i / 6, from[1] + (to[1] - from[1]) * i / 6], 1);
        await mouse('mouseReleased', to); await pause(60);
      },
      key: async (key, text) => { await q('Input.dispatchKeyEvent', { type: 'keyDown', key, code: key, text, windowsVirtualKeyCode: { Enter: 13, Tab: 9, Escape: 27, ArrowUp: 38, ArrowDown: 40, ArrowLeft: 37, ArrowRight: 39 }[key] }); await q('Input.dispatchKeyEvent', { type: 'keyUp', key, code: key }); await pause(40); },
      type: (text) => q('Input.insertText', { text }),
      shot: async (file) => { const { data } = await q('Page.captureScreenshot', { format: 'jpeg', quality: 88 }); writeFileSync(file, Buffer.from(data, 'base64')); },
      close: () => send('Target.disposeBrowserContext', { browserContextId }),
    };
  }
  return { page, close: async () => { socket.close(); child.kill(); await pause(300); rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } };
}

/** Elements that reach outside the window, or cut off their own text. */
export const LAYOUT = `(()=>{const bad=[],W=innerWidth,skip='svg,.vh,.fld,.tip,.svd,[data-cut]';
if(document.documentElement.scrollWidth>W+1)bad.push('page is wider than the window: '+document.documentElement.scrollWidth+' > '+W);
for(const e of document.querySelectorAll('body *')){if(e.closest(skip)||!e.offsetParent)continue;const r=e.getBoundingClientRect();if(!r.width)continue;
const name=e.tagName.toLowerCase()+'.'+(e.className||'')+' "'+e.textContent.trim().slice(0,30)+'"';
if(r.right>W+1.5&&!e.closest('[data-scroll]'))bad.push('outside: '+name);
if(e.matches('button,b,small,p,.sgm,.hd')&&e.scrollWidth>e.clientWidth+2&&getComputedStyle(e).display!=='inline'&&getComputedStyle(e).textOverflow!=='ellipsis')bad.push('cut off: '+name+' '+e.scrollWidth+'>'+e.clientWidth)}
return [...new Set(bad)].slice(0,12)})()`;

/** Buttons that are too small for a finger. */
export const TOUCH = `(()=>[...document.querySelectorAll('button,a,input:not([type=color]),select')].filter(e=>e.offsetParent&&!e.closest('svg')).map(e=>{const r=e.getBoundingClientRect(),a=getComputedStyle(e,'::after'),g=e.closest('.sgm,.svd')?8:0;return [r.width+g,r.height+g,e]}).filter(([w,h])=>w<40||h<40).map(([w,h,e])=>Math.round(w)+'x'+Math.round(h)+' '+(e.getAttribute('aria-label')||e.textContent).trim().slice(0,30)).slice(0,12))()`;

/** Dials of all sizes with long values: every text that leaves the round middle. Empty when all fit. */
export const DIALS = `import('./neu.js').then(async (m) => {
  const wrong = [];
  for (const size of [96, 106, 112, 128, 140, 150, 158]) for (const [value, text] of [[8], [50], [99], [100], [100, '100.0°'], [70, '1,234'], [40, '45.0°']]) {
    const d = m.dial({ size }); d.update({ value, text, sub: '2,209 rpm' }); document.body.append(d.node);
    const disc = d.node.querySelector('.c').getBoundingClientRect(), x = disc.x + disc.width / 2, y = disc.y + disc.height / 2;
    const b = d.node.querySelector('.c b'), range = document.createRange(); range.selectNodeContents(b);
    const r = range.getBoundingClientRect(), high = r.height * 0.32, middle = r.y + r.height / 2;
    const far = Math.max(...[r.left, r.right].flatMap((a) => [middle - high, middle + high].map((c) => Math.hypot(a - x, c - y)))) / (disc.width / 2);
    if (far > 1) wrong.push(size + ' ' + b.textContent + ' ' + far.toFixed(2));
    d.node.remove();
  }
  return wrong; })`;
