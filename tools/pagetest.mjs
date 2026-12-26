/* Checks the web page in a headless Chrome against the simulated computer.
 *
 *     node tools/pagetest.mjs [folder for pictures]
 *
 * Needs Node 22 or newer and Chrome or Chromium; no packages. PORT selects the
 * port (8396), PYTHON the interpreter. `tools/selftest.py` runs it as well. */
import { spawn, execFileSync } from 'node:child_process';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findChrome, launch, pause } from './browser.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PYTHON = process.env.PYTHON || 'python3', PORT = process.env.PORT || '8396';
const PICTURES = process.argv[2];
let failures = 0;
function check(name, actual = true, expected = true) {
  const good = JSON.stringify(actual) === JSON.stringify(expected);
  if (!good) failures += 1;
  console.log(good ? `  ok   ${name}` : `  FAIL ${name}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
}

if (!findChrome()) { console.log('  skip no Chrome or Chromium on this computer'); process.exit(process.env.CI ? 1 : 0); }

const devsim = join(HERE, 'devsim.py');
const server = spawn(PYTHON, [devsim, '--port', PORT, '--steady', '--step', '0.3', '--quiet-seconds', '0', '--log-level', 'error'], { stdio: ['ignore', 'pipe', 'inherit'] });
let words = '';
server.stdout.on('data', (part) => { words += part; });
const said = async (name) => {
  for (let i = 0; i < 150; i++) { const m = words.match(new RegExp(`^${name}: +(.+)$`, 'm')); if (m) return m[1]; await pause(100); }
  throw new Error('the simulation did not start');
};
const fault = (...options) => execFileSync(PYTHON, [devsim, '--at', folder, ...options]);
let browser, folder;

/** What the server has, read without the page's own code. */
const saved = (page) => page.run("fetch('/api/config').then(r=>r.json())");
/** A change by somebody else, made past the page. */
const elsewhere = (page, changes) => page.run(`(async()=>{const now=await (await fetch('/api/config')).json();
  const r=await fetch('/api/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({...${JSON.stringify(changes)},revision:now.revision})});return r.status})()`);
const wide = (page) => page.run('document.documentElement.scrollWidth - innerWidth');
const shown = (id) => `document.getElementById('${id}').open`;
const picture = (page, name) => PICTURES && page.shot(join(PICTURES, `${name}.jpg`));

try {
  folder = await said('folder');
  const key = await said('key'), url = await said('page');
  for (let i = 0; i < 100; i++) { if (await fetch(url).then((r) => r.ok).catch(() => false)) break; await pause(100); }
  browser = await launch();

  /* ---- a phone: everything fits, and a curve can be edited by touch ---- */
  const phone = await browser.page({ width: 390, height: 844, touch: true });
  await phone.open(url);
  await phone.until("document.querySelectorAll('#fans .card').length === 6", 'the fan cards');
  await phone.until("document.querySelectorAll('#disks tbody tr').length === 4", 'the drives');
  for (const width of [320, 390, 768, 1280]) {
    await phone.size(width, 844);
    await pause(120);
    check(`the page fits into ${width} pixels`, await wide(phone) <= 0);
  }
  await phone.size(390, 844);
  await picture(phone, 'phone');
  const card = "document.querySelector('#fans .card')";
  const count = `${card}.querySelectorAll('.curve .handle').length`;
  const before = await phone.run(count);
  await phone.click('#fans .card .curve-add');
  check('a point is added with a button', await phone.run(count), before + 1);
  check('the new point is selected', await phone.run(`${card}.querySelectorAll('.handle.selected').length`), 1);
  await phone.click('#fans .card .curve-remove');
  check('a point is removed with a button', await phone.run(count), before);
  check('without a selected point there is nothing to remove', await phone.run(`${card}.querySelector('.curve-remove').disabled`));
  for (const name of ['btn-settings', 'btn-sensors']) {
    await phone.click(`#${name}`);
    const box = await phone.run("(()=>{const d=document.querySelector('dialog[open]'),r=d.getBoundingClientRect();return [r.left>=0,r.right<=innerWidth,d.scrollWidth<=d.clientWidth]})()");
    check(`the dialog of ${name} fits on a phone`, box, [true, true, true]);
    await picture(phone, name);
    await phone.key('Escape');
  }

  /* ---- the key ---- */
  const page = await browser.page({ width: 1280, height: 900 });
  await page.open(url);
  await page.until("document.querySelectorAll('#fans .card').length === 6", 'the fan cards');
  await page.until("document.querySelectorAll('#disks tbody tr').length === 4", 'the drives');
  const rename = async (name) => {
    await page.run(`(()=>{const i=document.querySelector('#fans .card input.name');i.value=${JSON.stringify(name)};i.dispatchEvent(new Event('input'))})()`);
    await page.click('#btn-apply');
  };
  const enter = async (text) => {
    await page.run("document.getElementById('key-input').value=''");
    await page.click('#key-input'); await page.type(text); await page.key('Enter', '\r');
  };
  await rename('First');
  await page.until(shown('key-dialog'), 'the question for the key');
  await picture(page, 'key');
  await enter('not-the-key');
  await page.until("!document.getElementById('key-error').hidden", 'the answer to a wrong key');
  await page.click('#key-cancel');
  await pause(150);
  check('nothing is saved without the key', (await saved(page)).fans[0].name, 'Front');
  check('the change is still there to be saved', await page.run("!document.getElementById('btn-apply').disabled"));
  page.problems.length = 0;                 // the refusals above are logged by the browser
  await page.click('#btn-apply');
  await page.until(shown('key-dialog'), 'the question for the key');
  await enter(key);
  await page.until("document.getElementById('btn-apply').disabled", 'the saved change');
  check('the change is saved after the key was entered', (await saved(page)).fans[0].name, 'First');
  await rename('Second');
  await page.until("document.getElementById('btn-apply').disabled", 'the second change');
  check('the key is asked for only once', (await saved(page)).fans[0].name, 'Second');
  check('no script can read the session', await page.run('document.cookie'), '');

  /* ---- somebody else has saved in the meantime ---- */
  await page.run("(()=>{const i=document.querySelector('#fans .card input.name');i.value='Mine';i.dispatchEvent(new Event('input'))})()");
  check('another change is accepted', await elsewhere(page, { sensor_names: { 'cpro:temp1': 'Theirs' } }), 200);
  await page.click('#btn-apply');
  await page.until(shown('conflict-dialog'), 'the question about the newer settings');
  await picture(page, 'conflict');
  await page.click('#conflict-cancel');
  check('going back changes nothing', (await saved(page)).fans[0].name, 'Second');
  await page.click('#btn-apply');
  await page.until(shown('conflict-dialog'), 'the question again');
  await page.click('#conflict-theirs');
  await page.until("document.querySelector('#fans .card input.name').value === 'Second'", 'the newer settings');
  check('their change is kept', (await saved(page)).sensor_names['cpro:temp1'], 'Theirs');
  await page.run("(()=>{const i=document.querySelector('#fans .card input.name');i.value='Mine';i.dispatchEvent(new Event('input'))})()");
  await elsewhere(page, { sensor_names: { 'cpro:temp1': 'Again' } });
  await page.click('#btn-apply');
  await page.until(shown('conflict-dialog'), 'the question a third time');
  await page.click('#conflict-mine');
  await page.until("document.getElementById('btn-apply').disabled", 'my settings');
  check('saving mine replaces them', (await saved(page)).fans[0].name, 'Mine');

  /* ---- small settings are saved at once, whatever others do ---- */
  await page.click('#btn-settings');
  await elsewhere(page, { sensor_names: { 'cpro:temp1': 'Intake' } });
  await page.click('[data-theme-value="light"]');
  await page.until("fetch('/api/config').then(r=>r.json()).then(c=>c.ui.theme==='light')", 'the saved theme');
  check('no question for a small setting', await page.run(shown('conflict-dialog')), false);
  check('a small setting leaves the others alone', (await saved(page)).sensor_names['cpro:temp1'], 'Intake');
  check('there are limits for each kind of device', await page.run("document.querySelectorAll('.limit-row').length > 1"));
  await page.key('Escape');

  /* ---- faults are visible ---- */
  await elsewhere(page, { control: { stall_seconds: 10 } });
  check('nothing is wrong so far', page.problems.filter((text) => !/40[19]/.test(text)), []);
  fault('--stop-fan', '2', '--drop-sensor', 'cpro:temp1');
  await page.until("document.querySelectorAll('#fans .card')[1].textContent.includes('has stopped')", 'the stopped fan on its card', 60000);
  check('the stopped fan is named at the top', await page.run("document.getElementById('banner').textContent.includes('Processor')"));
  await picture(page, 'fault');
  check('no script error and nothing blocked on the phone', phone.problems, []);
  check('no script error and nothing blocked', page.problems.filter((text) => !/40[19]/.test(text)), []);
} catch (error) {
  check(`stopped: ${error.message}`, false);
} finally {
  await browser?.close();
  server.kill('SIGTERM');
  await new Promise((done) => (server.exitCode === null ? server.on('exit', done) : done()));
}
process.exit(failures ? 1 : 0);
