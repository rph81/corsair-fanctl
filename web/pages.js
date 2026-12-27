/* The settings: limits and alerts, the program itself, and the names of the sensors. */

import { accentPicker, ago, button, clamp, clock, confirmDialog, day, degrees, facts, h, icon, isNumber, segment, stepper, toast, toggle, valueColour, valueInk } from './neu.js';
import { app, command, explain, link, list, nameOf, patch, put, save, shortName, state } from './core.js';

// ---------------------------------------------------------------- sensors

const GROUPS = [
  ['Drives', (s) => s.kind === 'drive', 0], ['NVMe drives', (s) => s.kind === 'nvme', 0], ['Processor', (s) => s.kind === 'processor', 1],
  ['Probes on the fan controller', (s) => s.source === 'device', 1], ['Controller card', (s) => s.kind === 'controller', 1], ['Other sensors', () => true, 1]];

/** Names replace each other as one list, so the present list is always the base. */
const rename = (id, name) => save((config) => {
  const { [id]: _, ...others } = config.sensor_names;
  return { sensor_names: name ? { ...others, [id]: name } : others };
});

function sensors() {
  let shape = '';
  const sides = [h('div', { class: 'col' }), h('div', { class: 'col' })], rows = new Map(), notes = [];
  const reset = button('Original names', async () => {
    if (!(await confirmDialog('Original names', 'Every name that was given on this page is removed.', 'Remove the names'))) return;
    try { await save(() => ({ sensor_names: {} })); toast('The sensors have their original names again.'); } catch (error) { explain(error); }
  }, { class: 'low' });
  const node = h('section', { class: 'part sens', id: 'sensors' }, h('div', { class: 'hx' }, h('h2', null, 'Sensors'), h('span', { class: 'sp' }), reset), h('p', { class: 'sub' }, 'Give each sensor a name you recognise, and choose what appears in the history.'), h('div', { class: 'two' }, sides));

  function row(sensor) {
    const { id } = sensor, field = h('input', { class: 'fld', maxlength: 40, 'aria-label': `Name of ${sensor.default_label || sensor.label}`, onchange: async () => {
      const text = field.value.trim(), usual = shortName(sensor.default_label || sensor.label);
      if (text === nameOf(id)) return;
      try { await rename(id, text === usual ? '' : text); toast('Saved.'); } catch (error) { explain(error); field.value = nameOf(id); }
      app.poll();
    } });
    field.value = nameOf(id);
    const value = h('b'), note = h('small'), side = h('span', { class: 'gr' });
    let last = '';
    return { node: h('div', { class: 'sr' }, field, value, note, side), update(s) {
      const t = state.snapshot.temps[id], users = state.config.fans.filter((f) => f.enabled && f.sensors.includes(id)).map((f) => f.name);
      const lost = s.missing ? state.snapshot.fans.flatMap((f) => f.missing).find((m) => m.id === id) : null;
      if (document.activeElement !== field) field.value = nameOf(id);
      put(value, s.missing ? 'No answer' : degrees(t));
      value.style.setProperty('color', s.missing ? 'var(--bad)' : isNumber(t) ? valueInk(t, 'temp') : 'var(--st)');
      const slot = /\((\/dev\/\w+)\)$/.exec(s.default_label || s.label);
      put(note, lost ? `since ${clock(new Date(lost.since * 1000))}${isNumber(lost.last) ? `, last value ${degrees(lost.last)}` : ''}`
        : users.length ? `Used by ${list(users)}` : s.default_label ? shortName(s.default_label) : slot ? slot[1] : '');
      const shown = state.config.ui.chart_sensors.includes(id), key = `${s.missing} ${users.length > 0} ${shown}`;
      if (key === last) return;
      last = key;
      side.replaceChildren(s.missing ? h('span', { class: 'w cb' }, icon('warn'), 'Missing') : users.length ? h('span', { class: 'w cok' }, icon('ok'), 'In the graph')
        : button(shown ? 'In the graph' : 'Add to graph', () => {
          const now = state.config.ui.chart_sensors;
          patch({ ui: { chart_sensors: now.includes(id) ? now.filter((x) => x !== id) : [...now, id] } });
        }, { class: shown ? 'cur' : '', 'aria-pressed': shown }));
    } };
  }
  return { node, update() {
    const all = state.snapshot.sensors, now = all.map((s) => [s.id, s.label]).join();
    if (now !== shape && !node.contains(document.activeElement?.closest('.sr') || null)) {
      shape = now; rows.clear(); notes.length = 0;
      for (const side of sides) side.replaceChildren();
      const left = new Set(all);
      for (const [title, belongs, side] of GROUPS) {
        const mine = [...left].filter(belongs).sort((a, b) => b.id.endsWith(':max') - a.id.endsWith(':max'));
        if (!mine.length) continue;
        mine.forEach((s) => { left.delete(s); rows.set(s.id, row(s)); });
        const note = h('small'); notes.push([note, mine[0].source === 'storage']);
        sides[side].append(h('section', { class: 'pn' }, h('div', { class: 'hd' }, h('h3', null, title), note), mine.map((s) => rows.get(s.id).node)));
      }
      if (!all.length) sides[0].append(h('section', { class: 'pn' }, 'No temperature sensor has been found yet.'));
    }
    for (const [note, slow] of notes) put(note, `read ${ago(slow ? state.snapshot.storage.age : state.snapshot.loop_age)}`);
    for (const s of all) rows.get(s.id)?.update(s);
    reset.hidden = !Object.keys(state.config.sensor_names).length;
  } };
}

// ------------------------------------------------------- limits and alerts

const LOW = 35, HIGH = 120;

function limits() {
  const rows = new Map(), place = h('div', { class: 'lim' }), changes = () => state.limits?.changes || {};
  const keep = button('Save', async () => {
    const draft = state.limits;
    try {
      const mine = await save(() => draft.changes, draft.base);
      state.limits = null; toast(mine ? 'Saved.' : 'The settings of the other device were kept.');
    } catch (error) { explain(error); }
    app.poll();
  }, { class: 'go', 'data-do': 'save' });
  const undo = button('Discard', () => { state.limits = null; app.render(); });
  /** `path` is a section and a name in it. A value that is stored already is no change. */
  const set = (section, name, value) => {
    const draft = state.limits || { base: state.config, changes: {} }, part = { ...draft.changes[section] };
    const stored = state.config[section][name], next = value && typeof value === 'object' ? { ...part[name], ...value } : value;
    if (JSON.stringify(typeof next === 'object' && next ? { ...stored, ...next } : next) === JSON.stringify(stored)) delete part[name]; else part[name] = next;
    draft.changes = { ...draft.changes, [section]: part };
    if (!Object.keys(part).length) delete draft.changes[section];
    state.limits = Object.keys(draft.changes).length ? draft : null;
    app.render();
  };
  const chosen = (section, name) => changes()[section]?.[name] ?? state.config[section][name];

  const seconds = segment([[10, '10 s'], [30, '30 s'], [60, '60 s']], 30, (v) => set('control', 'stall_seconds', v), 'Alarm after');
  const mail = button('', () => set('alarms', 'email', !chosen('alarms', 'email')), { 'data-do': 'mail' });
  const test = button('Send a test', async () => { if (await command('/api/alarms/test', {})) toast('A test message is on its way.'); });
  const waiting = h('small', { class: 'ca' });
  const node = h('section', { class: 'part lims', id: 'limits' }, h('div', { class: 'hx' }, h('h2', null, 'Limits and alerts'), h('span', { class: 'sp' }), undo, keep), h('p', { class: 'sub' }, 'Drag a circle to move a limit, then save.'),
    h('ul', { class: 'pn lgd', 'aria-label': 'Legend' },
      h('li', null, h('i', { class: 'now' }), h('span', null, h('b', null, 'Bar'), 'The temperature now. Its colour goes from green to red with the heat, as on the dials.')),
      h('li', null, h('i', { class: 'ring warn' }), h('span', null, h('b', null, 'Message at'), 'You are told: on this page at once, by e-mail if it lasts a minute. The fans follow their curves.')),
      h('li', null, h('i', { class: 'ring full' }), h('span', null, h('b', null, 'Full speed at'), 'The fans act: all that follow this sensor run at 100 %, until it is 3° cooler.'))),
    place, h('section', { class: 'pn lm' }, h('div', null, h('h3', null, 'Stopped fan'), h('small', null, 'Only for fans with a speed signal')), h('div', { class: 'chs' }, h('small', null, 'Alarm after'), seconds.node)),
    h('section', { class: 'pn lm' }, h('div', null, h('h3', null, 'Alerts go to'), h('small', null, 'One message when it starts, one when it ends')), h('div', { class: 'chs' }, mail, test, waiting, h('small', { class: 'wrap' }, 'Home Assistant reads the alarms of this program by itself.'))));

  function row(kind) {
    const fill = h('i'), track = h('div', { class: 'trk' }, fill), note = h('small'), own = button('Automatic', async () => {
      if (state.limits) { set('limits', kind, state.config.limits[kind]); }
      if (state.config.limits[kind].warn === null && state.config.limits[kind].full === null) return;
      await patch({ limits: { [kind]: { warn: null, full: null } } }); app.poll();
    }, { class: 'low' });
    let now = { warn: 0, full: 0 }, top = 100;
    const place = (value) => `${clamp(value / top * 100, 0, 100)}%`;
    const move = (which, value) => {
      const v = Math.round(which === 'warn' ? clamp(value, LOW, now.full - 1) : clamp(value, now.warn + 1, HIGH));
      if (v !== now[which]) set('limits', kind, { [which]: v });
    };
    const marks = ['warn', 'full'].map((which) => {
      const text = h('span'), dot = h('div', { class: `mk ${which}`, role: 'slider', tabindex: 0, 'data-mark': `${kind} ${which}` }), tag = h('em', { class: which === 'warn' ? 'ca' : 'cb' }, text);
      let held = false;
      dot.addEventListener('pointerdown', (event) => { event.preventDefault(); dot.focus(); dot.setPointerCapture(event.pointerId); held = true; });
      dot.addEventListener('pointermove', (event) => { if (!held) return; const box = track.getBoundingClientRect(); move(which, (event.clientX - box.left) / box.width * top); });
      for (const name of ['pointerup', 'pointercancel']) dot.addEventListener(name, () => { held = false; });
      dot.addEventListener('keydown', (event) => {
        const step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1, PageUp: 5, PageDown: -5 }[event.key];
        if (step) { event.preventDefault(); move(which, now[which] + step); }
      });
      track.append(dot, tag);
      return { which, update(value, name) {
        const word = which === 'warn' ? 'Message at' : 'Full speed at';
        put(text, `${word} ${Math.round(value)}°`);
        for (const n of [dot, tag]) n.style.setProperty('left', place(value));
        tag.style.setProperty('--x', `${which === 'warn' ? -88 : clamp(value / top * 100, 12, 88) > 80 ? -80 : -12}%`);
        for (const [key, v] of [['aria-label', `${name}: ${word}`], ['aria-valuenow', Math.round(value)], ['aria-valuemin', LOW], ['aria-valuemax', HIGH], ['aria-valuetext', `${Math.round(value)} degrees`]]) dot.setAttribute(key, v);
      } };
    });
    return { node: h('section', { class: 'pn lm' }, h('div', null, h('h3', null, state.snapshot.limits[kind].name), note, own), track), update(limit) {
      const mine = changes().limits?.[kind] || {};
      now = { warn: mine.warn ?? limit.warn, full: mine.full ?? limit.full };
      top = Math.max(100, now.full, limit.reported || 0) > 100 ? HIGH : 100;
      put(note, `${isNumber(limit.reported) ? `Reported limit ${Math.round(limit.reported)}°` : 'No limit reported'} · now ${degrees(limit.now)}`);
      fill.style.setProperty('width', isNumber(limit.now) ? `calc(${place(limit.now)} - 4px)` : '0'); fill.style.setProperty('background', valueColour(limit.now || 0, 'temp'));
      marks.forEach((m) => m.update(now[m.which], limit.name));
      own.hidden = !limit.custom && !Object.keys(mine).length;
    } };
  }
  return { node, update() {
    const all = Object.entries(state.snapshot.limits).filter(([, l]) => l.count || l.custom);
    const ids = all.map(([kind]) => kind).join();
    if (place.dataset.ids !== ids) {
      place.dataset.ids = ids; rows.clear();
      for (const [kind] of all) rows.set(kind, row(kind));
      place.replaceChildren(...[...rows.values()].map((r) => r.node));
    }
    for (const [kind, limit] of all) rows.get(kind).update(limit);
    seconds.set(chosen('control', 'stall_seconds'));
    const on = chosen('alarms', 'email'), text = `${on}`;
    if (mail.dataset.text !== text) { mail.dataset.text = text; mail.replaceChildren(...(on ? [icon('ok')] : []), 'Server e-mail'); mail.classList.toggle('cur', on); mail.setAttribute('aria-pressed', on); }
    test.disabled = !state.config.alarms.email;
    put(waiting, state.snapshot.mail.waiting ? `${state.snapshot.mail.waiting} not sent yet` : ''); waiting.hidden = !state.snapshot.mail.waiting;
    keep.disabled = undo.hidden = !state.limits;
  } };
}

// --------------------------------------------------------------- settings

function general() {
  let known = '';
  const ui = () => state.config.ui, node = h('section', { class: 'part sets', id: 'general' }), rpm = new Map();
  const access = h('small'), program = h('div', { class: 'acp' });
  const lock = toggle('This device may change the fans', ' ', false, async (on) => {
    try { if (on) await link.unlock(); else await link.lock(); } catch (error) { explain(error); }
    await app.poll(); app.render();
  });
  lock.node.querySelector('small').replaceWith(access);
  const panel = (title, ...children) => h('section', { class: 'pn' }, h('h3', { class: 'hd' }, title), children);
  const line = (text, control) => h('div', { class: 'hd n wr' }, text, control.node);

  function build() {
    const picker = accentPicker({ accent: ui().accent, favourites: ui().favorites, onpick: (accent) => patch({ ui: { accent } }), onsave: (favorites) => patch({ ui: { favorites } }) });
    rpm.clear();
    const fans = state.snapshot.fans.filter((f) => f.connected).map((f) => {
      const cfg = state.config.fans.find((x) => x.index === f.index), note = h('small', { class: 'nx' });
      rpm.set(f.index, note);
      const choice = segment([[false, 'With speed signal'], [true, '2-wire']], cfg.two_wire, (two_wire) => patch({ fans: [{ index: f.index, two_wire }] }), `Speed signal of ${cfg.name}`);
      return h('div', { class: 'hd n wr' }, h('span', null, cfg.name, note), choice.node);
    });
    const away = state.snapshot.fans.filter((f) => !f.connected).map((f) => f.index);
    if (away.length) fans.push(toggle('Show outputs without a fan', away.length === 1 ? `Output ${away[0]} is free` : `Outputs ${list(away)} are free`, state.showAll, (on) => { state.showAll = on; }).node);
    node.replaceChildren(h('div', { class: 'hx' }, h('h2', null, 'General')), h('div', { class: 'col' },
      panel('Appearance', line('Surface', segment([['light', 'White'], ['dark', 'Black'], ['system', 'Automatic']], ui().theme, (theme) => patch({ ui: { theme } }), 'Surface')),
        line('Dials and bars', segment([['value', 'By value'], ['accent', 'Accent colour']], ui().dials, (dials) => patch({ ui: { dials } }), 'Colour of dials and bars')), picker.node),
      panel('Access', lock.node, h('small', { class: 'wrap' }, 'A new key is made on the server only, never on this page.'))),
    h('div', { class: 'col' },
      panel('If something fails', stepper('Fan power when a sensor is missing, at least', { value: state.config.control.failsafe_duty, low: 20, step: 5, text: (v) => `${v} %` }, (v) => patch({ control: { failsafe_duty: v } })).node,
        h('small', { class: 'wrap' }, 'A fan never runs slower than before the failure. The same value applies when the program stops.')),
      fans.length ? panel('Fans on this controller', fans) : null,
      panel('Program', stepper('History kept', { value: state.config.history.days, low: 1, high: 7, text: (v) => (v === 1 ? '1 day' : `${v} days`) }, (v) => patch({ history: { days: v } })).node, program)));
  }
  return { node, update() {
    const { snapshot, config } = state, fans = snapshot.fans.filter((f) => f.connected), now = JSON.stringify([config.ui, config.control, config.history.days, fans.map((f) => f.index), config.fans.map((f) => [f.name, f.two_wire])]);
    if (now !== known) { const id = document.activeElement?.closest?.('.sets') ? path(node, document.activeElement) : null; known = now; build(); if (id) at(node, id)?.focus({ preventScroll: true }); }
    for (const f of fans) if (rpm.has(f.index)) put(rpm.get(f.index), f.two_wire ? 'no speed wire' : isNumber(f.rpm) ? `${Math.round(f.rpm).toLocaleString('en-US')} rpm` : 'no speed signal');
    const { auth } = snapshot, end = auth.until ? new Date(auth.until * 1000) : null;
    lock.set(auth.unlocked);
    put(access, !auth.key_set ? 'No key has been made yet: sudo corsair-fanctl key --new' : auth.private === false ? 'Changes are made on the encrypted page' : !auth.unlocked ? 'The key is asked for before a change' : end ? `Unlocked until ${day(end)}` : 'Unlocked');
    const device = snapshot.device || {}, saved = snapshot.saved ? new Date(snapshot.saved * 1000) : null;
    program.replaceChildren(...facts([['Version', snapshot.version], ['Fan controller', snapshot.connected ? device.device || 'connected' : 'not connected'], ...(device.firmware ? [['Firmware', device.firmware]] : []),
      ...Object.entries(snapshot.volts || {}).map(([rail, volts]) => [`Supply ${rail.replace(/^\+/, '')}`, `${volts.toFixed(2)} V`]),
      ['Settings', saved ? `stored ${day(saved)}, ${clock(saved)}` : 'not stored yet'], ['Address of this page', location.host]]));
  } };
}
/** Where an element is, so that the same one has the focus after the page was built again. */
const path = (root, node) => { const out = []; for (let n = node; n && n !== root; n = n.parentElement) out.unshift([...n.parentElement.children].indexOf(n)); return out; };
const at = (root, steps) => steps.reduce((n, i) => n?.children[i], root);

export function settings() {
  const parts = [limits(), general(), sensors()];
  return { node: h('div', { class: 'pg all' }, parts.map((part) => part.node)), update() { for (const part of parts) part.update(); } };
}
