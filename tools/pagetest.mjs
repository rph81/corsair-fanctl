/* Checks the web page in a headless Chrome against the simulated computer.
 *
 *     node tools/pagetest.mjs [folder for pictures]
 *
 * Needs Node 22 or newer and Chrome or Chromium; no packages. PORT selects the
 * port (8396; the next one is used as well), PYTHON the interpreter.
 * `tools/selftest.py` runs it as well. */
import { spawn, execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findChrome, launch, pause, LAYOUT, TOUCH, DIALS } from './browser.mjs';

const HERE = dirname(fileURLToPath(import.meta.url)), devsim = join(HERE, 'devsim.py');
const PYTHON = process.env.PYTHON || 'python3', PORT = Number(process.env.PORT || 8396), PICTURES = process.argv[2];
const PAGES = ['fans', 'settings'], ONE = '.ed[data-fan="1"]';
if (PICTURES) mkdirSync(PICTURES, { recursive: true });
let failures = 0;
function check(name, actual = true, expected = true) {
  const good = JSON.stringify(actual) === JSON.stringify(expected);
  if (!good) failures += 1;
  console.log(good ? `  ok   ${name}` : `  FAIL ${name}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
}
if (!findChrome()) { console.log('  skip no Chrome or Chromium on this computer'); process.exit(process.env.CI ? 1 : 0); }

const started = [];
/** A simulated computer of its own, so that the parts below can run at the same time. */
async function simulate(port) {
  const program = spawn(PYTHON, [devsim, '--port', String(port), '--steady', '--step', '0.3', '--quiet-seconds', '0', '--log-level', 'error'], { stdio: ['ignore', 'pipe', 'inherit'] });
  started.push(program);
  let words = '';
  program.stdout.on('data', (part) => { words += part; });
  const said = async (name) => {
    for (let i = 0; i < 200; i++) { const m = words.match(new RegExp(`^${name}: +(.+)$`, 'm')); if (m) return m[1]; await pause(100); }
    throw new Error('the simulation did not start');
  };
  const folder = await said('folder'), key = await said('key'), url = await said('page');
  for (let i = 0; i < 100; i++) { if (await fetch(url).then((r) => r.ok).catch(() => false)) break; await pause(100); }
  const headers = { 'Content-Type': 'application/json', Authorization: `Bearer ${key}` };
  const saved = () => fetch(`${url}api/config`).then((r) => r.json());
  return {
    key, url, saved,
    state: () => fetch(`${url}api/state`).then((r) => r.json()),
    fault: (...options) => execFileSync(PYTHON, [devsim, '--at', folder, ...options]),
    /** A change by somebody else, made past the page. */
    elsewhere: async (changes) => (await fetch(`${url}api/config`, { method: 'PUT', headers, body: JSON.stringify({ ...changes, revision: (await saved()).revision }) })).status,
  };
}
const until = async (test, what, limit = 9000) => {
  for (const end = Date.now() + limit; Date.now() < end; await pause(80)) if (await test()) return;
  throw new Error(`waited in vain for ${what}`);
};
/** What every part needs of a page. */
async function visit(browser, sim, options) {
  const page = await browser.page(options);
  await page.open(sim.url);
  await page.until("document.querySelectorAll('.ed').length === 5 && document.querySelectorAll('button.dk').length === 4", 'the fans and the drives');
  const click = page.click;
  return Object.assign(page, {
    // A page behind another one draws rarely: let it finish scrolling before the click.
    click: async (selector) => {
      const moved = await page.run(`(()=>{const y=scrollY;document.querySelector(${JSON.stringify(selector)})?.scrollIntoView({block:'center'});return y!==scrollY})()`);
      if (moved) await pause(250);
      await click(selector);
    },
    go: async (name) => { await page.run(`location.hash = '${name}'`); await page.until(`document.querySelector('main ${name === 'fans' ? '.fans' : '.all'}')`, name); await pause(150); },
    count: (selector) => page.run(`document.querySelectorAll(${JSON.stringify(selector)}).length`),
    text: (selector) => page.run(`document.querySelector(${JSON.stringify(selector)})?.innerText || ''`),
    /** Press the button with these words. */
    press: async (words, within = 'body', tries = 5) => {
      // A list that is drawn anew just now takes the mark with it.
      try { await page.mark(words, within); await page.click('[data-test]'); } catch (error) { if (tries < 2) throw error; await pause(150); await page.press(words, within, tries - 1); }
    },
    mark: (words, within) => page.run(`(()=>{for(const b of document.querySelectorAll('[data-test]'))delete b.dataset.test;
        const b=[...document.querySelector(${JSON.stringify(within)}).querySelectorAll('button')].find(b=>b.getClientRects().length&&b.innerText.trim()===${JSON.stringify(words)});if(!b)throw new Error('no button ${words}');b.dataset.test=1})()`),
    fill: async (selector, words) => { await page.run(`(()=>{const i=document.querySelector(${JSON.stringify(selector)});i.focus();i.select()})()`); await page.type(words); await page.run('document.activeElement.blur()'); },
    fits: async (name) => {
      check(`${name}: nothing is wider than the screen`, await page.run('document.documentElement.scrollWidth - innerWidth') <= 0);
      check(`${name}: nothing is cut off`, await page.run(LAYOUT), []);
    },
    picture: (name) => PICTURES && page.shot(join(PICTURES, `${name}.jpg`)),
    // Refusals that a part provokes are logged by the browser as well.
    wrong: () => page.problems.filter((text) => !/40[139]/.test(text)),
  });
}
const DIALOG = "document.querySelector('dialog[open]')?.getAttribute('aria-label') || ''";
const asks = (page, label) => page.until(`(${DIALOG}) === ${JSON.stringify(label)}`, `the window “${label}”`);
const closed = (page) => page.until("!document.querySelector('dialog[open]')", 'the window to close');
const rename = async (page, name) => {
  await page.click('[data-do=more]'); await asks(page, 'More settings');
  await page.fill('dialog [name=name]', name); await page.press('Done', 'dialog'); await closed(page);
};
const enter = async (page, key) => { await asks(page, 'Unlock changes'); await page.fill('dialog input', key); await page.press('Unlock', 'dialog'); };

/* ---- the key is entered on the encrypted page only ---- */
async function encrypted(browser, sim) {
  const secure = new URL(sim.url); secure.protocol = 'https:'; secure.port = Number(secure.port) + 100;
  const page = await visit(browser, sim, { width: 390, height: 844, touch: true });
  // The program sees this browser on its own computer. Let it answer as for another device.
  await page.run(`{const real=window.fetch;window.fetch=async(...a)=>{const r=await real(...a);if(!String(a[0]).includes('api/state'))return r;const s=await r.json();s.auth.private=false;s.auth.secure_port=window.away?null:${secure.port};return new Response(JSON.stringify(s),{status:200,headers:{'Content-Type':'application/json'}})}}`);
  await page.until("import('./core.js').then(m=>m.state.snapshot?.auth.private===false)", 'the answer for another device');
  await page.click('#lock'); await asks(page, 'Changes need the encrypted page');
  check('the way to the encrypted page', await page.run("document.querySelector('dialog a.go').href"), secure.href.replace(/\/$/, '') + '/' + new URL(await page.run('location.href')).hash);
  await page.fits('the way to the encrypted page, 390 pixels'); await page.picture('phone-encrypted');
  await page.press('Only view', 'dialog'); await closed(page);
  await page.run('window.away=true'); await page.until("import('./core.js').then(m=>m.state.snapshot?.auth.secure_port===null)", 'the lost address');
  await page.click('#lock'); await asks(page, 'Changes need the encrypted page');
  check('no way that leads nowhere', await page.run("document.querySelectorAll('dialog a').length"), 0);
  await page.press('Only view', 'dialog'); await closed(page);
  const safe = await visit(browser, { ...sim, url: secure.href }, { width: 390, height: 844, touch: true });
  await safe.click('#lock'); await enter(safe, sim.key); await closed(safe);
  await safe.until("document.getElementById('lock').textContent === 'Unlocked'", 'the unlocked encrypted page');
  check('the encrypted page is unlocked', await safe.run('location.protocol'), 'https:');
  check('and nothing is blocked there', safe.wrong(), []);
}

/* ---- every page fits, on a phone and on a computer; faults are visible ---- */
async function looks(browser, sim) {
  await encrypted(browser, sim);
  const phone = await visit(browser, sim, { width: 390, height: 844, touch: true }), wide = await visit(browser, sim, { width: 1280, height: 850, dark: true });
  for (const name of PAGES) {
    await Promise.all([phone.go(name), wide.go(name)]);
    for (const width of [360, 390]) { await phone.size(width, 844); await pause(120); await phone.fits(`${name}, ${width} pixels`); }
    check(`${name}: everything can be pressed with a finger`, await phone.run(TOUCH), []);
    for (const width of [768, 1024, 1280]) { await wide.size(width, 850); await pause(120); await wide.fits(`${name}, ${width} pixels`); }
    await phone.picture(`phone-${name}`); await wide.picture(`wide-${name}`);
  }
  await phone.go('fans'); await wide.go('fans');
  check('everything is on one page: fans, drives, other sensors, graphs', [await wide.count('.ed .crs'), await wide.count('button.dk'), await wide.count('div.dk') > 3, await wide.count('.hg .hst')], [5, 4, true, 2]);
  check('the single cores of the processor are left to the settings', /Core \d/.test(await wide.text('main')), false);
  for (const old of ['limits', 'sensors']) { await wide.run(`location.hash = '${old}'`); await wide.until("document.querySelector('main .all')", old); check(`the earlier page “${old}” is a part of the settings`, await wide.count(`#${old}`), 1); await wide.go('fans'); }
  // A large monitor: larger signs, everything side by side, and the mouse still meets what it points at.
  for (const [width, height] of [[2560, 1300], [3840, 2010]]) { await wide.size(width, height); await pause(400); await wide.fits(`large monitor, ${width} pixels`); }
  await wide.until("new Set([...document.querySelectorAll('.ed')].map(e=>Math.round(e.getBoundingClientRect().top))).size === 1", 'all fans side by side');
  check('on a large monitor each kind of temperature takes one row', await wide.run("[...document.querySelectorAll('.dks')].map(r=>new Set([...r.children].map(e=>Math.round(e.getBoundingClientRect().top))).size)"), [1, 1]);
  check('and the page needs no scrolling', await wide.run('document.documentElement.scrollHeight - innerHeight') <= 0);
  await wide.go('settings'); await wide.fits('settings, large monitor'); await wide.picture('large-settings'); await wide.go('fans'); await wide.picture('large-fans');
  const at = await wide.spot(`${ONE} .crs .pt[data-i="2"]`);
  await wide.drag(at, [at[0], at[1] - 40]);
  const after = await wide.spot(`${ONE} .crs .pt[data-i="2"]`);
  check('a point follows the mouse', Math.abs(after[1] - at[1] + 40) < 6);
  await wide.press('Discard'); await wide.size(1280, 850); await pause(300);
  const points = `${ONE} .crs .pt`, before = await phone.count(points);
  await phone.click(`${ONE} [aria-label="Add point"]`);
  check('a point is added with a button', await phone.count(points), before + 1);
  check('the new point is selected', await phone.count(`${ONE} .crs .pt.cur`), 1);
  await phone.click(`${ONE} [aria-label="Remove point"]`);
  check('a point is removed with a button', await phone.count(points), before);
  check('without a selected point there is nothing to remove', await phone.run("document.querySelector('.pts [aria-label=\"Remove point\"]').disabled"));
  for (const [selector, label] of [['[data-do=more]', 'More settings'], ['[data-do=sensors]', 'Sensors'], ['button.dk', 'Drive 1'], ['#lock', 'Unlock changes']]) {
    await phone.click(selector); await asks(phone, label);
    check(`the window “${label}” fits on a phone`, await phone.run("(()=>{const d=document.querySelector('dialog[open]'),r=d.getBoundingClientRect();return [r.left>=0,r.right<=innerWidth,r.bottom<=innerHeight,d.scrollWidth<=d.clientWidth,/null|undefined|NaN/.test(d.innerText)]})()"), [true, true, true, true, false]);
    await phone.picture(`phone-${label}`); await phone.key('Escape'); await closed(phone);
  }
  check('a serial number is not shown without the key', (await sim.state()).storage.drives.map((d) => d.serial), [null, null, null, null]);

  check('nothing is reported so far', await wide.run("document.getElementById('notes').hidden"));
  await sim.elsewhere({ control: { stall_seconds: 10 } });
  sim.fault('--stop-fan', '2', '--drop-sensor', 'cpro:temp3');
  await wide.until("document.querySelectorAll('.ed')[1].innerText.includes('Not turning')", 'the stopped fan', 40000);
  await wide.until("document.querySelectorAll('.ed')[3].innerText.includes('Sensor missing')", 'the missing sensor', 9000);
  check('the stopped fan is named at the top', /Processor.*has stopped/.test(await wide.text('#notes')));
  check('the two-wire fan is not reported', /Not turning/.test(await wide.run("document.querySelectorAll('.ed')[4].innerText")), false);
  await wide.picture('wide-fault');
  check('the missing sensor is marked among the temperatures', /no answer/.test(await wide.text('.vals')));
  await wide.fits('fans with a fault');
  await wide.go('settings');
  check('the missing sensor says since when', /No answer[\s\S]*since \d\d:\d\d, last value/.test(await wide.text('#sensors')));
  await wide.fits('settings with a fault');
  check('no script error and nothing blocked on the phone', phone.wrong(), []);
  check('no script error and nothing blocked on the computer', wide.wrong(), []);
}

/* ---- the key, changes by others, and what each page saves ---- */
async function works(browser, sim) {
  const page = await visit(browser, sim, { width: 1280, height: 900, dark: true }), fan = async (i = 0) => (await sim.saved()).fans[i];
  const keep = "document.querySelector('[data-do=save]')";
  check('without a change there is nothing to save', await page.run(`${keep}.hidden`), true);
  await rename(page, 'First');
  check('a change waits to be saved', await page.run(`${keep}.hidden`), false);
  check('the card with the change says so, the others do not', await page.run("[...document.querySelectorAll('.ed')].map((e)=>[...e.querySelectorAll('.wt,.ft .bt')].filter((x)=>!x.hidden).map((x)=>x.textContent.split(' ')[0]).filter((x)=>['Find','Not','Discard','Save'].includes(x)).join())"), ['Not,Discard,Save', 'Find', 'Find', 'Find', 'Find']);
  await page.go('settings'); check('the settings show that something on the main page is not saved', await page.count('#done.un'), 1); await page.go('fans');
  check('and it is still there', await page.run(`${keep}.hidden`), false);
  await page.click('[data-do=save]'); await enter(page, 'not-the-key');
  await page.until("document.querySelector('dialog [role=alert]').textContent.includes('not correct')", 'the answer to a wrong key');
  await page.press('Only view', 'dialog'); await closed(page);
  check('nothing is saved without the key', (await fan()).name, 'Front');
  check('the change is still there to be saved', await page.run(`${keep}.hidden`), false);
  await page.click('[data-do=save]'); await enter(page, sim.key);
  await page.until(`${keep}.hidden`, 'the saved change');
  check('the change is saved after the key was entered', (await fan()).name, 'First');
  await rename(page, '<b id=evil>Second</b>'); await page.click('[data-do=save]'); await page.until(`${keep}.hidden`, 'the second change');
  check('the key is asked for only once', (await fan()).name, '<b id=evil>Second</b>');
  check('a name never becomes a part of the page', await page.count('#evil'), 0);
  check('no script can read the session, and no key is stored', await page.run('[document.cookie, localStorage.length, sessionStorage.length]'), ['', 0, 0]);

  // Somebody else changes something else: that is no reason to ask.
  await rename(page, 'Mine');
  check('another device saves', await sim.elsewhere({ sensor_names: { 'cpro:temp1': 'Theirs' } }), 200);
  await page.click('[data-do=save]'); await page.until(`${keep}.hidden`, 'the change next to another one');
  check('both changes are kept', [(await fan()).name, (await sim.saved()).sensor_names['cpro:temp1']], ['Mine', 'Theirs']);
  // The same setting: here only a person can decide.
  for (const [button, result, open] of [['Go back', 'Theirs 1', true], ['Keep theirs', 'Theirs 2', false], ['Save mine', 'Mine 3', false]]) {
    const n = result.slice(-1);
    await rename(page, `Mine ${n}`);
    await sim.elsewhere({ fans: [{ index: 1, name: `Theirs ${n}` }] });
    await page.click('[data-do=save]'); await asks(page, 'Changed elsewhere');
    await page.press(button, 'dialog'); await closed(page); await pause(400);
    check(`“${button}” does what it says`, [(await fan()).name, await page.run(`!${keep}.hidden`)], [result, open]);
    if (open) { await page.press('Discard'); check('a change can be discarded', await page.text('.ed h2'), 'Theirs 1'); }
  }

  // A curve with the mouse and with the keyboard.
  const spot = await page.spot('.crs .pt[data-i="2"]');
  await page.drag(spot, [spot[0] + 12, spot[1] - 15]); await page.key('ArrowUp'); await page.click('[data-do=save]');
  await page.until(`${keep}.hidden`, 'the saved curve');
  const moved = (await fan()).curve[2];
  check('a point was moved', [moved[0] > 50 && moved[0] < 60, moved[1] > 50 && moved[1] < 75], [true, true]);

  // Manual speed: from the present one, turned with the keyboard, and it ends.
  await page.press('Manual');
  await until(async () => (await sim.state()).fans[0].reason === 'manual', 'the manual speed');
  await page.until("document.querySelector('.ed .dl').getAttribute('role') === 'slider'", 'the dial that can be turned');
  await page.run("document.querySelector('.ed .dl').focus()"); await page.key('End');
  await until(async () => (await sim.state()).fans[0].target === 100, 'the turned dial');
  const left = (await sim.state()).fans[0].until - Date.now() / 1000;
  check('a manual speed lasts an hour at first', left > 3500 && left <= 3601);
  // Every fan has its own time, and "No limit" has none.
  const second = '.ed[data-fan="2"]', times = async () => (await sim.state()).fans.slice(0, 2).map((f) => [f.reason, f.manual_seconds, f.permanent]);
  const lit = (card) => page.run(`document.querySelector('${card} .lasts .cur')?.textContent`);
  await page.press('30 min', '.ed .lasts'); await page.press('Manual', `${second} .md`);
  await page.until(`document.querySelector('${second} .lasts .bt')`, 'the times of the second fan');
  await page.press('No limit', `${second} .lasts`);
  await until(async () => (await sim.state()).fans[1].permanent, 'the speed without a limit');
  await page.until(`document.querySelector('${second} .lasts .cur')?.textContent === 'No limit'`, 'the chosen time');
  check('two fans have two times', await times(), [['manual', 1800, false], ['manual', null, true]]);
  check('each card shows its own', [await lit('.ed'), await lit(second)], ['30 min', 'No limit']);
  check('with its end', [/until \d/.test(await page.text('.ed .lasts')), /until/.test(await page.text(`${second} .lasts`))], [true, false]);
  await page.until(`document.querySelector('${second} .dl').getAttribute('role') === 'slider'`, 'the second dial');
  await page.run(`document.querySelector('${second} .dl').focus()`); await page.key('End');
  await until(async () => (await sim.state()).fans[1].target === 100, 'the second dial at full speed');
  check('turning the dial leaves both times alone', await times(), [['manual', 1800, false], ['manual', null, true]]);
  await page.open(await page.run('location.href'));
  await page.until(`document.querySelector('${second} .lasts .cur')`, 'the page loaded again');
  check('a reload shows the same', [await lit('.ed'), await lit(second)], ['30 min', 'No limit']);
  await page.press('Curve', `${second} .md`); await until(async () => (await sim.state()).fans[1].reason === 'curve', 'the second curve');
  await page.press('Curve', '.ed .md');
  await until(async () => (await sim.state()).fans[0].reason === 'curve', 'the curve again');
  check('the curve is used again', (await sim.state()).fans[0].until, null);

  // Sensors: a name, the original name again, and the graph.
  await page.go('settings');
  const field = '[aria-label="Name of Commander Pro · Probe 2"]';
  await page.fill(field, 'Drive cage'); await until(async () => (await sim.saved()).sensor_names['cpro:temp2'] === 'Drive cage', 'the name');
  await page.fill(field, ''); await page.run(`document.querySelector('${field}').dispatchEvent(new Event('change'))`);
  await until(async () => !(await sim.saved()).sensor_names['cpro:temp2'], 'the original name');
  check('other names stay', (await sim.saved()).sensor_names['cpro:temp1'], 'Theirs');
  await page.press('Add to graph'); await until(async () => (await sim.saved()).ui.chart_sensors.length === 1, 'the sensor in the graph');

  // The history: lines on and off, enlarging, and back.
  await page.go('fans');
  await page.until("document.querySelectorAll('.hg')[1].querySelectorAll('circle').length === 5", 'five fans in the graph');
  await page.click('.hg:last-child .chs button');
  check('a name switches its line off', await page.run("document.querySelectorAll('.hg')[1].querySelectorAll('.hst circle').length"), 4);
  check('a long value stays within the middle of a dial', await page.run(DIALS), []);
  check('twelve lines have twelve colours', await page.run("import('./neu.js').then(m=>new Set([...Array(12).keys()].map(i=>{const e=document.createElement('i');e.style.color=m.lineColour(i);document.body.append(e);const c=getComputedStyle(e).color;e.remove();return c})).size)"), 12);
  check('the added sensor is in the graph', /Drive 1/.test(await page.text('.hg .chs')));
  const [x, y] = await page.spot('.hst', 0.3, 0.5);
  await page.drag([x, y], [x + 200, y]);
  check('a part can be enlarged', await page.run("getComputedStyle(document.querySelector('.whole')).display !== 'none'"));
  await page.press('Show all');
  check('and the whole time shown again', await page.run("document.querySelector('.whole').hidden"));
  await page.press('7 days'); await page.until("/\\d\\d\\.\\d\\d\\./.test(document.querySelector('.hst').textContent)", 'seven days');

  // Limits with the keyboard.
  await page.go('settings');
  // Safari enlarges a moving calc() twice on an enlarged page; this browser does not, so the form of the value is checked.
  check('the width of a bar is a plain percentage', await page.run("[...document.querySelectorAll('.trk i,.bar i')].every(i=>/^[\\d.]+%$/.test(i.style.width))"));
  await page.run("document.querySelector('[data-mark=\"drive warn\"]').focus()"); await page.key('ArrowLeft'); await page.key('ArrowLeft');
  check('the limits can be saved after a change', await page.run(`${keep}.hidden`), false);
  check('a limit is not used before it is saved', (await sim.state()).limits.drive.warn, 60);
  await page.click('[data-do=save]'); await until(async () => (await sim.state()).limits.drive.warn === 58, 'the new limit');
  await page.until("[...document.querySelectorAll('.lm .low')].some(b=>!b.hidden)", 'the way back');
  await page.press('Automatic'); await until(async () => (await sim.state()).limits.drive.warn === 60, 'the automatic limit');
  await page.run("document.querySelector('[data-mark=\"drive full\"]').focus()"); for (let i = 0; i < 9; i++) await page.key('ArrowRight');
  await page.click('[data-do=save]'); await page.until("document.querySelector('#toast.on.bad')?.textContent.includes('74')", 'the refusal of a limit above that of the drives');
  check('a refused limit is not used', (await sim.state()).limits.drive.full, 66);
  await page.go('fans'); check('the main page shows a limit that is not saved', await page.count('#open.un'), 1); await page.go('settings');
  await page.press('Discard');

  // Outputs without a fan are shown on request.
  await page.run("[...document.querySelectorAll('#general [role=switch]')].find(b=>b.textContent.startsWith('Show outputs')).click()");
  await page.go('fans'); check('an output without a fan can be shown', await page.count('.ed'), 6); await page.go('settings');

  // Small settings are saved at once.
  await page.press('White'); await until(async () => (await sim.saved()).ui.theme === 'light', 'the surface');
  await page.click('[aria-label=Orange]'); await until(async () => (await sim.saved()).ui.accent === '#ff8800', 'the accent colour');
  check('the page has the new look', await page.run("[document.documentElement.style.colorScheme, document.documentElement.style.getPropertyValue('--acc')]"), ['light', '#ff8800']);
  await page.press('Accent colour'); await until(async () => (await sim.saved()).ui.dials === 'accent', 'the colour of the dials');
  check('the end of the access is shown', /Unlocked until \d\d\.\d\d\.\d{4}/.test(await page.text('.sets')));
  await page.click('#lock'); await page.until("document.getElementById('lock').innerText === 'Locked'", 'the locked page');
  check('a locked page cannot change anything', await page.run("fetch('/api/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:'{}'}).then(r=>r.status)"), 401);
  check('no script error and nothing blocked', page.wrong().filter((text) => !/status of 400/.test(text)), []);
}

let browser;
try {
  browser = await launch();
  // ONLY=looks or ONLY=works runs one part alone.
  const parts = await Promise.allSettled([[looks, PORT], [works, PORT + 1]].filter(([p]) => !process.env.ONLY || p.name === process.env.ONLY).map(async ([part, port]) => part(browser, await simulate(port))));
  for (const part of parts) if (part.status === 'rejected') check(`stopped: ${part.reason.stack}`, false);
} catch (error) {
  check(`stopped: ${error.message}`, false);
} finally {
  await browser?.close();
  for (const program of started) program.kill('SIGTERM');
  await Promise.all(started.map((program) => new Promise((done) => (program.exitCode === null && program.signalCode === null ? program.on('exit', done) : done()))));
}
process.exit(failures ? 1 : 0);
