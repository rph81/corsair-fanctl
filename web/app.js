/* The frame around the pages: menu, alarms, reading. */

import { button, clock, h, icon, setLook } from './neu.js';
import { app, applyLook, link, state, take } from './core.js';
import { fans } from './fans.js';
import { history } from './history.js';
import { limits, sensors, settings } from './pages.js';

const POLL_MS = 2000;
const PAGES = [['fans', 'Fans', 'fan', fans], ['history', 'History', 'usage', history], ['sensors', 'Sensors', 'temps', sensors],
  ['limits', 'Limits and alerts', 'warn', limits], ['settings', 'Settings', 'settings', settings]];

const main = document.getElementById('main'), menu = document.getElementById('menu'), notes = document.getElementById('notes');
const buttons = new Map(PAGES.map(([id, name, sign]) => [id, h('a', { href: `#${id}`, 'data-page': id }, icon(sign), h('span', null, name === 'Limits and alerts' ? ['Limits', h('span', { class: 'lng' }, ' and alerts')] : name))]));
menu.append(...buttons.values());
const lock = button('', () => (state.snapshot?.auth.unlocked ? link.lock() : link.unlock()).then(() => app.poll()), { id: 'lock', hidden: true });
document.getElementById('top').append(lock);

let current = null;
app.go = (id) => {
  const page = PAGES.find(([name]) => name === id) || PAGES[0];
  current?.remove?.(); state.page = page[0];
  for (const [name, node] of buttons) { node.classList.toggle('cur', name === page[0]); if (name === page[0]) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current'); }
  document.title = `${page[1]} · Fan control`;
  if (!state.snapshot) return;
  current = page[3](); main.replaceChildren(current.node);
  scrollTo(0, 0); app.render();
};
addEventListener('hashchange', () => app.go(location.hash.slice(1)));

function drawFrame() {
  const s = state.snapshot, lines = [];
  if (state.lost) lines.push(['bad', `${state.lost.text}${s ? ` The values below are from ${clock(new Date(state.lost.since))}.` : ''}`]);
  if (s) {
    for (const alarm of s.alarms) lines.push([alarm.level === 'bad' ? 'bad' : 'am', alarm.text, clock(new Date(alarm.since * 1000))]);
    if (!s.alarms.length) for (const text of new Set([s.error, s.warning])) if (text) lines.push(['am', text]);
    const open = s.auth.unlocked;
    if (lock.dataset.open !== String(open)) { lock.dataset.open = open; lock.replaceChildren(icon(open ? 'open' : 'lock'), open ? 'Unlocked' : 'Locked'); lock.title = open ? 'Lock this device' : 'Unlock changes on this device'; }
    lock.hidden = false;
  }
  const text = JSON.stringify(lines);
  if (notes.dataset.text !== text) {
    notes.dataset.text = text; notes.hidden = !lines.length;
    notes.replaceChildren(...lines.map(([level, words, since]) => h('div', { class: level === 'bad' ? 'cb' : 'ca' }, icon('warn'), h('span', null, words), since ? h('small', null, `since ${since}`) : null)));
  }
  buttons.get('fans').classList.toggle('un', state.drafts.size > 0); buttons.get('limits').classList.toggle('un', Boolean(state.limits));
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
app.go(location.hash.slice(1));
app.poll();
setInterval(app.poll, POLL_MS);               // a browser slows this down by itself in the background
