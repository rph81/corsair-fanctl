/* The page: every fan with its curve, all temperatures, and the history. */

import { ago, bar, button, clock, curveEditor, degrees, dial, dialog, facts, h, icon, isNumber, segment, stepper, toast, toggle, valueColour, whole } from './neu.js';
import { history } from './history.js';
import { app, command, connected, edit, fanSettings, nameOf, put, saveFan, sensorOf, state } from './core.js';

const LASTS = [[1800, '30 min'], [3600, '1 h'], [14400, '4 h'], [0, 'No limit']];
const MODES = { curve: 'Curve', fixed: 'Fixed speed', off: 'Off' };
const MIXES = [['max', 'Hottest'], ['avg', 'Average'], ['min', 'Coolest']];

/** What a fan does now: [colour class, sign, one or two words, a sentence]. */
function status(fan) {
  const missing = fan.missing.map((s) => s.label);
  if (!fan.connected) return ['', '', 'Not connected', 'Nothing is connected to this output.'];
  if (fan.stopped) return ['cb', 'warn', 'Not turning', `Powered at ${Math.round(fan.duty)} %, but there is no speed signal. The other fans run faster meanwhile.`];
  if (fan.reason === 'emergency') return ['cb', 'warn', 'Too hot', 'A sensor is too hot, so the fan runs at full speed.'];
  if (missing.length) return ['cb', 'warn', 'Sensor missing', `${missing.join(', ')} no longer answers. The fan does not run slower than before.`];
  return {
    manual: ['ca', 'clock', 'Manual', ''],
    test: ['ca', 'clock', 'Test', 'This fan is being tested.'],
    raised: ['ca', 'warn', 'Faster', 'Another fan has stopped, so this one runs faster.'],
    'no-sensors': ['ca', 'warn', 'No sensor', 'No sensor is chosen, so the fan runs at the safe speed.'],
    'sensors-unavailable': ['cb', 'warn', 'Sensor missing', 'A sensor no longer answers. The fan does not run slower than before.'],
    starting: ['', 'clock', 'Starting', 'The fan control is starting.'],
    stopped: ['cok', 'ok', 'Resting', 'It is cool enough, so the fan stands still.'],
    fixed: ['cok', 'ok', 'Fixed', 'The same speed at every temperature.'],
    off: ['', '', 'Off', 'Switched off in its settings.'],
    disabled: ['', '', 'Not controlled', 'This program leaves the fan alone.'],
  }[fan.reason] || ['cok', 'ok', 'Curve', ''];
}
const mark = ([cls, sign, word]) => h('span', { class: `w ${cls}` }, sign ? icon(sign) : null, word);
const speed = (fan) => (fan.two_wire ? '2-wire fan' : isNumber(fan.rpm) ? `${whole(fan.rpm)} rpm` : 'no speed signal');
const find = (index) => state.snapshot.fans.find((fan) => fan.index === index);

/** From this temperature of its sensors the fan runs at full speed. */
function fullFrom(sensors) {
  const limits = sensors.map((id) => state.snapshot.limits[sensorOf(id)?.kind]?.full).filter(isNumber);
  return limits.length ? Math.min(...limits) : null;
}

/** How many go side by side in `room`, without a lonely one in the last row. */
function columns(count, room, each) {
  const most = Math.max(1, Math.floor(room / each));
  return count <= most ? count : Math.ceil(count / Math.ceil(count / most));
}

export function overview() {
  let shape = '';
  const cards = new Map(), place = h('div', { class: 'cards' }), values = temperatures(), past = history();
  const node = h('div', { class: 'pg fans' }, place, values.node, past.node);
  const clear = () => { for (const card of cards.values()) card.remove(); cards.clear(); };
  return { node, remove() { clear(); past.remove(); }, update() {
    const all = state.snapshot.fans, there = all.filter(connected);
    const visible = state.showAll || !there.length ? all : there, now = visible.map((f) => f.index).join();
    if (now !== shape) {
      shape = now; clear();
      for (const f of visible) cards.set(f.index, fanCard(f.index));
      place.replaceChildren(...[...cards.values()].map((card) => card.node));
    }
    place.style.setProperty('--k', columns(visible.length, state.room[0] - 32, 420));
    for (const card of cards.values()) card.update();
    values.update(); past.update();
  } };
}

function fanCard(index) {
  let timer = null, held = 0, label = '', footer = '', body = '', chips = '', asked = null, lasts = 3600;   // the time chosen last for this fan
  const manual = (duty, time) => command(`/api/fan/${index}/override`, { duty: Math.round(duty), ...time });
  const d = dial({ size: 150, label: 'Fan power in per cent', onturn(value, done) {
    // Sent while turning, but not for every pixel. The end stays what it is.
    held = Date.now(); clearTimeout(timer);
    const send = () => { if (find(index)?.override) manual(value, { keep: true }); };
    if (done) send(); else timer = setTimeout(send, 250);
  } });
  const mode = h('div', { class: 'md' }), after = h('div', { class: 'chs lasts' }), note = h('small', { class: 'why' });
  const title = h('h2'), state2 = h('span', { class: 'st' }), points = h('div', { class: 'chs pts' }), hol = h('div', { class: 'hol' }), follows = h('div', { class: 'chs fo' });
  const curve = curveEditor({ label: 'Fan curve', onchange: (next) => edit(index, { curve: next }), onselect: () => drawPoints() });
  const long = (text) => h('span', { class: 'lng' }, text);
  const add = button([icon('plus', 16), long('Add point')], () => curve.add(), { 'aria-label': 'Add point', title: 'Add point' }), less = button([icon('minus', 16), long('Remove point')], () => curve.remove(), { 'aria-label': 'Remove point', title: 'Remove point' });
  points.append(add, less);
  const identify = button(h('span', null, 'Find', long(' this fan')), async () => {
    if (await command(`/api/fan/${index}/identify`, { duty: 100, seconds: 5 })) toast(`${fanSettings(index).name} runs at full speed for 5 seconds.`);
  }, { title: 'It runs at full speed for 5 seconds' });
  const undo = button('Discard', () => { state.drafts.delete(index); curve.update({ points: fanSettings(index).curve }); app.render(); });
  const keep = button('Save', () => saveFan(index), { class: 'go', 'data-do': 'save' }), waits = h('small', { class: 'wt lng' }, 'Not saved yet');
  const more = button(h('span', null, 'More', long(' settings')), () => moreSettings(index), { 'data-do': 'more' });
  const foot = h('div', { class: 'chs ft' }, points, identify, h('span', { class: 'sp' }), more, waits, undo, keep);
  const node = h('section', { class: 'pn ed', 'data-fan': index }, h('div', { class: 'hd' }, title, state2),
    h('div', { class: 'now' }, d.node, h('div', { class: 'by' }, mode, after, note, follows)), hol, foot);
  const drawPoints = () => { less.disabled = fanSettings(index).curve.length < 3 || curve.chosen < 0; add.disabled = fanSettings(index).curve.length >= 24; };

  function pick(next) {
    const f = find(index);
    // From the present speed, so that the fan never lurches.
    if (next === 'manual') manual(f.duty, { seconds: lasts }); else command(`/api/fan/${index}/override`, { clear: true });
    asked = { next, until: Date.now() + 4000 };
  }

  return { node, remove() { clearTimeout(timer); curve.destroy(); }, update() {
    const f = find(index), cfg = fanSettings(index), what = status(f), byHand = f.override && f.reason !== 'test';
    if (asked && (asked.next === 'manual') === byHand) asked = null;
    if (!d.turning && Date.now() - held > 1500) d.update({ value: f.connected ? f.duty : null, text: undefined, sub: f.connected ? speed(f) : 'not connected', fault: f.stopped, turn: byHand });
    // The two states, the first of them named after what the fan does otherwise.
    const wanted = `${cfg.mode} ${f.connected && cfg.enabled}`;
    if (wanted !== label) {
      label = wanted;
      const choice = segment([['auto', MODES[cfg.mode]], ['manual', 'Manual']], byHand ? 'manual' : 'auto', pick, 'Speed');
      mode.replaceChildren(choice.node); mode.choice = choice;
      choice.node.lastChild.disabled = !f.connected || !cfg.enabled;
    }
    if (!asked || Date.now() > asked.until) mode.choice.set(byHand ? 'manual' : 'auto');
    const chosen = f.permanent ? 0 : f.manual_seconds, end = f.until ? clock(new Date(f.until * 1000)) : '';
    const wantAfter = byHand ? `${chosen} ${end}` : '';
    if (wantAfter !== footer) {
      footer = wantAfter;
      const choice = ([seconds, word]) => button(word, () => {
        if (seconds) lasts = seconds;            // "No limit" is never the start of the next manual speed
        manual(find(index).duty, seconds ? { seconds } : { permanent: true });
      }, { class: seconds === chosen ? 'cur' : '', 'aria-pressed': String(seconds === chosen), title: seconds ? '' : `Until you press ${MODES[cfg.mode]}` });
      after.replaceChildren(...(byHand ? [h('small', null, 'Turn the dial. Manual for'), ...LASTS.map(choice), end ? h('small', { class: 'at' }, `until ${end}`) : null].filter(Boolean) : []));
    }
    put(note, what[3] || (f.two_wire && !byHand ? 'This fan has no speed wire. Its temperature is watched instead.' : ''));
    note.classList.toggle('cb', what[0] === 'cb');
    const info = state.snapshot.device?.fans.find((x) => x.index === index)?.note;
    put(title, cfg.name); note.title = info || '';
    if (info && !what[3]) put(note, info);
    note.hidden = !note.textContent;
    const word = what.join(); if (state2.dataset.word !== word) { state2.dataset.word = word; state2.replaceChildren(mark(what)); }

    const kind = cfg.enabled ? cfg.mode : 'none';
    if (kind !== body) {
      body = kind;
      hol.classList.toggle('plain', kind !== 'curve'); points.hidden = kind !== 'curve';
      hol.replaceChildren(kind === 'curve' ? curve.node : h('div', { class: 'say' }, ...{
        fixed: [stepper('Fixed speed', { value: cfg.fixed_duty, step: 5, text: (v) => `${v} %` }, (v) => edit(index, { fixed_duty: v })).node, h('p', null, 'The temperature does not change this speed. Only a sensor that is too hot does: then the fan runs at full speed.')],
        off: [h('p', null, 'This fan is switched off. It still runs at full speed when a sensor is too hot.')],
        none: [h('p', null, 'This program does not control this fan. It can be switched on under “More settings”.')],
      }[kind]));
    }
    if (kind === 'curve') { curve.update({ points: cfg.curve, now: f.connected ? [f.control_temp, f.duty] : null, limit: fullFrom(cfg.sensors), editable: true }); drawPoints(); }
    const linked = JSON.stringify([kind, cfg.sensors.map(nameOf), cfg.mix]);
    if (linked !== chips) {
      chips = linked;
      const ask = () => sensorDialog(index);
      follows.replaceChildren(...(kind !== 'curve' ? [] : [h('small', null, cfg.sensors.length > 1 ? { max: 'Follows the hottest of', avg: 'Follows the average of', min: 'Follows the coolest of' }[cfg.mix] : 'Follows'),
        ...cfg.sensors.map((id) => button(nameOf(id), ask, { class: 'cur' })), button([icon('plus', 16), h('span', { class: 'lng' }, 'Sensor')], ask, { 'data-do': 'sensors', 'aria-label': 'Choose the sensors', title: 'Choose the sensors' })]));
    }
    identify.disabled = !f.connected || !cfg.enabled;
    // Only a lasting change has to be saved. While one waits, its buttons take the place of “Find this fan”.
    const unsaved = state.drafts.has(index);
    if (!unsaved && [undo, keep].includes(document.activeElement)) more.focus({ preventScroll: true });
    waits.hidden = undo.hidden = keep.hidden = !unsaved; identify.hidden = unsaved;
  } };
}

// ---------------------------------------------------------------- dialogs

function sensorDialog(index) {
  return dialog((close) => {
    const cfg = fanSettings(index), chosen = cfg.sensors, offered = [...state.snapshot.sensors];
    for (const id of chosen) if (!offered.some((s) => s.id === id)) offered.push({ id, label: id, missing: true });
    // Those in use first, so that they are seen without scrolling.
    offered.sort((a, b) => chosen.includes(b.id) - chosen.includes(a.id));
    const items = offered.map((sensor) => {
      const item = toggle(nameOf(sensor.id), sensor.missing ? 'no answer' : degrees(state.snapshot.temps[sensor.id]), chosen.includes(sensor.id), (on) => {
        const now = fanSettings(index).sensors;
        if (on && now.length >= 8) { toast('A fan can follow 8 sensors at most.'); item.set(false); return; }
        edit(index, { sensors: on ? [...now, sensor.id] : now.filter((id) => id !== sensor.id) });
      });
      return item.node;
    });
    return [h('div', { class: 'hd big' }, `Sensors of ${cfg.name}`), h('div', { class: 'opts' }, items),
      h('div', { class: 'hd n wr' }, 'With several sensors it follows', segment(MIXES, cfg.mix, (mix) => edit(index, { mix }), 'Which temperature counts').node),
      h('div', { class: 'chs end' }, button('Done', () => close(), { class: 'go', autofocus: true }))];
  }, 'Sensors');
}

function moreSettings(index) {
  return dialog((close) => {
    const cfg = fanSettings(index);
    const number = (key, label, unit, low, high, step = 1, empty = '') => {
      const field = h('input', { type: 'number', class: 'fld', min: low, max: high, step, value: cfg[key] === null ? '' : cfg[key], placeholder: empty, name: key, onchange: () => {
        if (field.value === '' && empty) { edit(index, { [key]: null }); return; }
        const value = Number(field.value), ok = field.value !== '' && Number.isFinite(value);
        const next = ok ? Math.min(high, Math.max(low, value)) : fanSettings(index)[key];
        field.value = next; edit(index, { [key]: next });
      } });
      return h('label', { class: 'f0' }, `${label}, ${unit}`, field);
    };
    const name = h('input', { class: 'fld', type: 'text', maxlength: 40, name: 'name', value: cfg.name, onchange: () => { const text = name.value.trim(); if (text) edit(index, { name: text }); else name.value = fanSettings(index).name; } });
    const line = (text, control) => h('div', { class: 'hd n wr' }, text, control.node);
    return [h('div', { class: 'hd big' }, `Fan ${index}`), h('label', { class: 'f0' }, 'Name', name),
      toggle('This program controls the fan', '', cfg.enabled, (enabled) => edit(index, { enabled })).node,
      line('Speed', segment(Object.entries(MODES), cfg.mode, (next) => edit(index, { mode: next }), 'Speed')),
      h('div', { class: 'grid2' }, number('min_duty', 'Never slower than', '%', 0, 100), number('max_duty', 'Never faster than', '%', 0, 100),
        number('stop_below', 'Stands still below', '°', 0, 100, 1, 'never'), number('hysteresis', 'Slows down when cooler by', '°', 0, 20, 0.5),
        number('ramp_up', 'Speeds up by', '% per second', 0.5, 100, 0.5), number('ramp_down', 'Slows down by', '% per second', 0.5, 100, 0.5),
        number('spin_up_duty', 'Power for starting', '%', 0, 100), number('spin_up_ms', 'Time for starting', 'ms', 0, 5000, 50)),
      line('Speed signal', segment([[false, 'With'], [true, '2-wire fan']], cfg.two_wire, (two_wire) => edit(index, { two_wire }), 'Speed signal')),
      line('Connection', segment([[null, 'Automatic'], ['dc', '3-pin'], ['pwm', '4-pin']], cfg.force_mode, (force_mode) => edit(index, { force_mode }), 'Connection')),
      h('small', { class: 'wrap' }, 'A 2-wire fan cannot report its speed, so it is never reported as stopped. Change the connection only if a fan is not detected.'),
      h('div', { class: 'chs end' }, h('small', { class: 'sp wrap' }, 'The changes are used once they are saved on the card of the fan.'), button('Done', () => close(), { class: 'go', autofocus: true }))];
  }, 'More settings');
}

// ----------------------------------------------------------------- drives

/** Everything that is measured: the drives, and beside them the other sensors. */
function temperatures() {
  const disks = drives(), others = sensorTiles(), node = h('div', { class: 'vals' }, disks.node, others.node);
  return { node, update() {
    disks.update(); others.update();
    const parts = [disks, others].filter((part) => !part.node.hidden).map((part) => `${Math.max(3, part.count)}fr`);
    // Beside each other the tiles may be narrower, so that they stay in one row.
    const wide = state.room[0] >= 1700; node.classList.toggle('slim', wide); node.style.setProperty('--parts', wide ? parts.join(' ') : '1fr');
    for (const part of [disks, others]) if (part.count) part.row.style.setProperty('--k', columns(part.count, part.row.clientWidth + (wide ? 10 : 12), wide ? 88 : 116));
  } };
}

function tileOf(onclick) {
  const name = h('small'), value = h('b'), b = bar(0), note = h('small', { class: 'more' });
  const node = onclick ? h('button', { type: 'button', class: 'dk', onclick }, name, value, b.node, note) : h('div', { class: 'dk' }, name, value, b.node, note);
  return { node, set(title, t, share, text = '', bad = false) {
    put(name, title); name.title = title; put(value, isNumber(t) ? degrees(t, 0) : 'no value');
    b.update(isNumber(t) ? share : null, isNumber(t) ? valueColour(t, 'temp') : null);
    put(note, text); note.title = text; note.hidden = !text; note.classList.toggle('cb', bad);
  } };
}

function sensorTiles() {
  let shape = null, count = 0;
  const note = h('small'), row = h('div', { class: 'dks' }), tiles = new Map(), node = h('section', { class: 'pn drv' }, h('div', { class: 'hd' }, h('h2', null, 'Temperatures'), note), row);
  // The cores of a processor follow its own value; they are listed in the settings.
  const core = (s) => s.kind === 'processor' && / Core \d+$/.test(s.default_label || s.label);
  return { node, row, get count() { return count; }, update() {
    const used = new Set(state.config.fans.flatMap((f) => (f.enabled ? f.sensors : [])));
    const all = state.snapshot.sensors.filter((s) => s.kind !== 'drive' && (used.has(s.id) || (!core(s) && !s.id.endsWith(':max')))), now = all.map((s) => s.id).join();
    count = all.length; node.hidden = !count;
    if (now !== shape) { shape = now; tiles.clear(); for (const s of all) tiles.set(s.id, tileOf()); row.replaceChildren(...[...tiles.values()].map((t) => t.node)); }
    put(note, `read ${ago(state.snapshot.loop_age)}`);
    for (const s of all) {
      const t = state.snapshot.temps[s.id], full = state.snapshot.limits[s.kind]?.full || 100;
      tiles.get(s.id).set(nameOf(s.id), t, t / full * 100, s.missing ? 'no answer' : '', s.missing);
    }
  } };
}

function drives() {
  let shape = null, count = 0;
  const note = h('small'), row = h('div', { class: 'dks' }), problem = h('div', { class: 'stl', hidden: true }), tiles = new Map();
  const node = h('section', { class: 'pn drv' }, h('div', { class: 'hd' }, h('h2', null, 'Drives'), note), problem, row);
  const title = (drive) => (sensorOf(drive.id) ? nameOf(drive.id) : drive.slot === null ? `Drive ${drive.channel}:${drive.device}` : `Drive ${drive.slot}`);
  return { node, row, get count() { return count; }, update() {
    const s = state.snapshot.storage, limit = state.snapshot.limits.drive;
    node.hidden = !s?.enabled;
    if (!s?.enabled) return;
    const text = s.error || (s.controller_error ? `Controller card: ${s.controller_error}` : '') || (s.stale ? 'These values are old. The fans do not slow down until there are new ones.' : '');
    problem.hidden = !text; if (problem.dataset.text !== text) { problem.dataset.text = text; problem.replaceChildren(icon('warn'), h('span', null, text)); }
    put(note, [limit ? `full fan speed from ${Math.round(limit.full)}°` : '', `read ${ago(s.age)}`].filter(Boolean).join(' · '));
    const now = s.drives.map((d) => d.id).join();
    count = s.drives.length;
    if (now !== shape) {
      shape = now; tiles.clear();
      for (const d of s.drives) tiles.set(d.id, tileOf(() => driveDialog(d.id, title(d))));
      row.replaceChildren(...[...tiles.values()].map((t) => t.node));
    }
    for (const d of s.drives) {
      const most = d.temperature_threshold || limit?.reported || 74;
      const more = [isNumber(d.temperature_max) ? `peak ${degrees(d.temperature_max, 0)}` : '', isNumber(d.usage_remaining) ? `life ${Math.round(d.usage_remaining)} %` : ''].filter(Boolean).join('\n');
      tiles.get(d.id).set(title(d), d.temperature, d.temperature / most * 100, d.smart_warning ? 'reports a fault' : more, d.smart_warning);
    }
  } };
}

function driveDialog(id, name) {
  const d = state.snapshot.storage.drives.find((x) => x.id === id), known = (value, text) => (value === null || value === undefined || value === '' ? 'not reported' : text ?? value);
  const life = isNumber(d.usage_remaining) ? bar(d.usage_remaining, valueColour(100 - d.usage_remaining)).node : null;
  return dialog((close) => [
    h('div', { class: 'hd big' }, name), d.smart_warning ? h('div', { class: 'stl cb' }, icon('warn'), 'The drive itself reports a fault. Replace it soon.') : null,
    h('div', { class: 'acp' }, facts([
      ['Model', known([d.vendor, d.model].filter(Boolean).join(' '))], ['Serial number', d.serial || (state.snapshot.auth.unlocked ? 'not reported' : 'visible after unlocking')],
      ['Place', [d.slot === null ? '' : `slot ${d.slot}`, d.path].filter(Boolean).join(', ') || 'not reported'],
      ['Temperature', isNumber(d.temperature) ? degrees(d.temperature, 0) : 'no value'], ['Highest so far', known(d.temperature_max, degrees(d.temperature_max, 0))],
      ['Limit of the drive', known(d.temperature_threshold, degrees(d.temperature_threshold, 0))],
      ['Hours in use', known(d.power_on_hours, whole(d.power_on_hours))], ['State', known(d.state)], ['Last failure', d.last_failure || 'none'],
      ['Life that is left', known(d.usage_remaining, `${Math.round(d.usage_remaining)} %`)]]), life),
    h('div', { class: 'chs end' }, button('Close', () => close(), { class: 'go' }))], name);
}
