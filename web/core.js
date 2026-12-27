/* What every page needs: the state, reading, changing and a few texts. */

import { button, dialog, encryptedAddress, h, server, ServerError, setLook, toast } from './neu.js';

export const state = {
  showAll: false,          // also outputs without a fan
  snapshot: null,          // the last answer of /api/state
  config: null,            // the settings with their revision, never changed in place
  page: 'fans',
  drafts: new Map(),       // changed and not yet saved: fan number -> {base, changes}
  limits: null,            // the same for the page of the limits
  range: '1h', shown: {},  // the graphs: time, and which lines were switched on or off
  saving: 0, savedAt: 0,   // an answer from before a change says nothing about it
  lost: null,              // why this page cannot reach the program
};

/** Set by app.js. The pages call these, so that they need not know it. */
export const app = { go() {}, render() {}, poll() {} };

export const link = server({
  keyText: 'Anyone at home can view this page. Changing a fan needs the key. It is made on the server with “sudo corsair-fanctl key --new”.',
  elsewhere: () => encryptedAddress(state.snapshot?.auth),
  onaccess: (open) => { if (state.snapshot) state.snapshot.auth.unlocked = open; },
});

export const message = (title, text, command) => dialog((close) => [
  h('div', { class: 'hd big' }, title), h('p', null, text), command ? h('code', { class: 'cmd' }, command) : null,
  h('div', { class: 'chs end' }, button('Close', () => close(), { class: 'go' }))], title);

/** Say why a change was not made. */
export function explain(error) {
  if (error.status === undefined) throw error;                       // a mistake in this page
  if (error.status === 403 && error.message.includes('key --new')) {
    message('This change needs a key', 'No key has been made yet. Create one on the server:', 'sudo corsair-fanctl key --new');
  } else toast(error.message, true);
}

// ----------------------------------------------------------------- saving

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const fanIn = (list, index) => (list || []).find((fan) => fan.index === index) || {};

/** Whether something that `patch` changes in `old` was changed differently in `now`. */
function clash(old, patch, now, whole = false) {
  const names = whole ? new Set([...Object.keys(old || {}), ...Object.keys(patch)]) : Object.keys(patch);
  return [...names].some((name) => {
    const want = patch[name], was = old?.[name], is = now?.[name];
    if (same(want, was)) return false;
    if (name === 'fans') return want.some((fan) => clash(fanIn(was, fan.index), fan, fanIn(is, fan.index)));
    // The names of the sensors are one list for the server, but not for people.
    if (isObject(want)) return clash(was, want, is, name === 'sensor_names');
    return !same(was, is) && !same(want, is);
  });
}

const askWhich = () => dialog((close) => [
  h('div', { class: 'hd big' }, 'Changed elsewhere'),
  h('p', null, 'Another device has saved the same setting in the meantime. Only one of the two can stay.'),
  h('div', { class: 'chs three' }, button('Go back', () => close(), { 'data-do': 'back' }), button('Keep theirs', () => close('theirs'), { 'data-do': 'theirs' }),
    button('Save mine', () => close('mine'), { class: 'go', 'data-do': 'mine' }))], 'Changed elsewhere');

export function take(config, revision = config.revision) {
  state.config = { ...config, revision };
  applyLook();
}

let queue = Promise.resolve();
/**
 * Save settings, one change after the other. `make(config)` returns what is to be
 * changed in these settings; `base` is what the person saw when the change began.
 * True when it was saved, false when the settings of the other device were kept.
 */
export function save(make, base = state.config) {
  const result = queue.then(() => saveNow(make, base));
  queue = result.catch(() => {});
  return result;
}

async function saveNow(make, base) {
  state.saving++;
  try {
    let agreed = false;
    for (let tries = 0; ; tries++) {
      const present = state.config;
      if (!agreed && clash(base, make(base), present)) {
        const choice = await askWhich();
        if (choice === 'theirs') return false;
        if (choice !== 'mine') throw new ServerError(409, 'Nothing was saved. Your change is still here.');
        agreed = true;
      }
      try {
        take(await link.change('PUT', '/api/config', { ...make(present), revision: present.revision }));
        return true;
      } catch (error) {
        if (error.status !== 409 || tries > 3) throw error;
        take(await link.get('/api/config'));
      }
    }
  } finally { state.saving--; state.savedAt = Date.now(); app.render(); }
}

/** For small settings: at once here, and stored. */
export function patch(changes) {
  const base = state.config;
  if (changes.ui) take({ ...base, ui: { ...base.ui, ...changes.ui } }, base.revision);
  return save(() => changes, base).catch((error) => { take(base); explain(error); app.poll(); return false; });
}

/** A command to a fan. True when it was carried out. */
export async function command(path, body) {
  try { await link.change('POST', path, body); return true; } catch (error) { explain(error); return false; } finally { app.poll(); }
}

/** A large monitor gets half of its room as larger signs and the other half as wider pages. */
export function enlarge() {
  const scale = innerWidth > 1180 ? Math.min(2.5, Math.max(1, (1 + Math.min(innerWidth / 1440, innerHeight / 860)) / 2)) : 1;
  const root = document.documentElement.style;
  state.room = [innerWidth / scale, innerHeight / scale];
  root.setProperty('zoom', scale); root.setProperty('--vh', `${innerHeight / scale / 100}px`);
}

export function applyLook() {
  const ui = state.config.ui;
  setLook({ surface: ui.theme === 'system' ? 'auto' : ui.theme, accent: ui.accent, dials: ui.dials });
}

// ------------------------------------------------------------ fans, sensors

/** The settings of a fan, with what was changed on this page and is not saved yet. */
export const fanSettings = (index) => ({ ...fanIn(state.config.fans, index), ...state.drafts.get(index)?.changes });

export function edit(index, changes) {
  const draft = state.drafts.get(index) || { base: state.config, changes: {} }, stored = fanIn(state.config.fans, index);
  draft.changes = Object.fromEntries(Object.entries({ ...draft.changes, ...changes }).filter(([name, value]) => !same(value, stored[name])));
  if (Object.keys(draft.changes).length) state.drafts.set(index, draft); else state.drafts.delete(index);
  app.render();
}

export async function saveFan(index) {
  const draft = state.drafts.get(index);
  if (!draft) return;
  try {
    const mine = await save(() => ({ fans: [{ index, ...draft.changes }] }), draft.base);
    state.drafts.delete(index);
    toast(mine ? 'Saved.' : 'The settings of the other device were kept.');
  } catch (error) { explain(error); }
  app.render(); app.poll();
}

/** A sensor name without the words that the heading above it already says. */
export function shortName(label, limit = 26) {
  let text = String(label || '');
  if (/· Hottest drive$/.test(text)) text = 'Hottest drive';
  else if (/· Hottest sensor$/.test(text)) text = 'Controller hottest';
  else if (/^CPU .*· Package id \d+$/.test(text)) text = 'Processor';
  else if (/^NVMe · Composite$/.test(text)) text = 'NVMe drive';
  else if (/^Disk · Slot \d+/.test(text)) text = text.replace(/^Disk · Slot (\d+).*$/, 'Drive $1');
  else if (/^Commander Pro · /.test(text)) text = text.slice(16);
  else if (/^CPU .*· Core \d+$/.test(text)) text = text.replace(/^.*· /, '');
  else if (text.includes(' · ')) text = text.split(' · ').join(' ');
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}
export const sensorOf = (id) => state.snapshot.sensors.find((sensor) => sensor.id === id);
/** The name as it is shown: a name that somebody gave is never shortened. */
export const nameOf = (id) => { const s = sensorOf(id); return !s ? shortName(id) : s.default_label ? s.label : shortName(s.label); };
export const connected = (fan) => Boolean(fan?.connected);
export const list = (words) => (words.length < 2 ? words.join('') : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`);

/** Set text only when it differs, so that nothing on the screen flickers. */
export function put(node, text) { if (node.textContent !== text) node.textContent = text; }
