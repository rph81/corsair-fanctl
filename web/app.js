/* The frame around the page: header, alarms, reading. Everything is on one page; behind it are only the settings. */

import { button, clock, h, icon, setLook } from './neu.js';
import { app, applyLook, enlarge, link, state, take } from './core.js';
import { overview } from './fans.js';
import { settings } from './pages.js';

const POLL_MS = 2000;

const main = document.getElementById('main'), notes = document.getElementById('notes'), header = document.getElementById('top'), volts = document.getElementById('volts');
const lock = button('', () => (state.snapshot?.auth.unlocked ? link.lock() : link.unlock()).then(() => app.poll()), { id: 'lock', hidden: true });
const open = h('a', { class: 'bt', href: '#settings', id: 'open' }, icon('settings'), h('span', null, 'Settings')), done = h('a', { class: 'bt go', href: '#fans', id: 'done' }, 'Done');
header.append(lock, open, done);

let current = null;
app.go = (id) => {
  // The names of the earlier pages still lead to the right place.
  const inside = ['settings', 'limits', 'sensors'].includes(id);
  state.page = inside ? 'settings' : 'fans';
  current?.remove?.(); current = null; open.hidden = inside; done.hidden = !inside;
  header.querySelector('h1').textContent = inside ? 'Settings' : 'Fan control';
  document.title = inside ? 'Settings · Fan control' : 'Fan control';
  if (!state.snapshot) return;
  current = inside ? settings() : overview(); main.replaceChildren(current.node);
  scrollTo(0, 0); app.render();
  if (inside && id !== 'settings') document.getElementById(id)?.scrollIntoView();
};
addEventListener('hashchange', () => app.go(location.hash.slice(1)));

function drawFrame() {
  const s = state.snapshot, lines = [];
  if (state.lost) lines.push(['bad', `${state.lost.text}${s ? ` The values below are from ${clock(new Date(state.lost.since))}.` : ''}`]);
  if (s) {
    for (const alarm of s.alarms) lines.push([alarm.level === 'bad' ? 'bad' : 'am', alarm.text, clock(new Date(alarm.since * 1000))]);
    if (!s.alarms.length) for (const text of new Set([s.error, s.warning])) if (text) lines.push(['am', text]);
    const free = s.auth.unlocked;
    if (lock.dataset.open !== String(free)) { lock.dataset.open = free; lock.replaceChildren(icon(free ? 'open' : 'lock'), h('span', null, free ? 'Unlocked' : 'Locked')); lock.title = free ? 'Lock this device' : 'Unlock changes on this device'; }
    lock.hidden = false;
    const supply = Object.entries(s.volts || {}).map(([rail, value]) => `${rail.replace(/^\+/, '')}: ${value.toFixed(2)} V`).join('    ');
    if (volts.textContent !== supply) volts.textContent = supply;
  }
  const text = JSON.stringify(lines);
  if (notes.dataset.text !== text) {
    notes.dataset.text = text; notes.hidden = !lines.length;
    notes.replaceChildren(...lines.map(([level, words, since]) => h('div', { class: level === 'bad' ? 'cb' : 'ca' }, icon('warn'), h('span', null, words), since ? h('small', null, `since ${since}`) : null)));
  }
  open.classList.toggle('un', Boolean(state.limits)); done.classList.toggle('un', state.drafts.size > 0);
}
app.render = () => { drawFrame(); if (state.snapshot && current) current.update(); };

let polling = null;
app.poll = () => { polling ||= read().finally(() => { polling = null; }); return polling; };
async function read() {
  const asked = Date.now();
  try {
    const snapshot = await link.get('/api/state');
    // After an update this page is replaced by the one that belongs to it.
    if (state.version && snapshot.version !== state.version && !unsaved()) { location.reload(); return; }
    const first = !state.snapshot;
    state.version = snapshot.version; state.lost = null; state.snapshot = snapshot;
    if (!state.config || (!state.saving && asked > state.savedAt && snapshot.revision !== state.config.revision)) take(snapshot.config, snapshot.revision);
    if (first) { applyLook(); app.go(location.hash.slice(1)); } else app.render();
  } catch (error) {
    if (error.status === undefined) throw error;                     // a mistake in this page
    state.lost = { since: state.lost?.since || Date.now(), text: error.message };
    app.render();
  }
}

const unsaved = () => state.drafts.size > 0 || state.limits !== null;
addEventListener('beforeunload', (event) => { if (unsaved()) event.preventDefault(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) app.poll(); });
setLook({ surface: 'dark' });
window.addEventListener('resize', () => { enlarge(); app.render(); }); enlarge();
app.go(location.hash.slice(1));
app.poll();
setInterval(app.poll, POLL_MS);               // a browser slows this down by itself in the background
