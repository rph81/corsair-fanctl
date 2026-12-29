/* The interface kit of corsair-fanctl and proxmox-rackdash.
 *
 * The same file is used in both repositories. It has no dependencies.
 *
 * Two rules keep it safe:
 *  - Elements are built with `h()` and `s()`. Text always becomes a text node,
 *    so a machine or sensor name can never turn into markup.
 *  - Styles are set as properties, never as style attributes, so the pages
 *    work under a content policy without 'unsafe-inline'.
 */

// ---------------------------------------------------------------- elements

const SVG = 'http://www.w3.org/2000/svg';

function fill(node, props, children) {
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name === 'style') {
      for (const [key, v] of Object.entries(value)) node.style.setProperty(key, v);
    } else if (name.startsWith('on')) {
      node.addEventListener(name.slice(2), value);
    } else if (name === 'data') {
      Object.assign(node.dataset, value);
    } else if (name === 'value' || name === 'checked' || name === 'disabled') {
      node[name] = value;
    } else {
      node.setAttribute(name, value === true ? '' : value);
    }
  }
  for (const child of children.flat(3)) {
    if (child === undefined || child === null || child === false || child === '') continue;
    node.append(child);
  }
  return node;
}

/** An HTML element: h('p', {class: 'x', onclick: f}, 'text', other). */
export const h = (tag, props, ...children) => fill(document.createElement(tag), props, children);
/** An SVG element. */
export const s = (tag, props, ...children) => fill(document.createElementNS(SVG, tag), props, children);

const PATHS = {
  overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  usage: 'M3 12h4l3 8 4-16 3 8h4',
  temps: 'M14 14.76V5a2 2 0 1 0-4 0v9.76a4 4 0 1 0 4 0z',
  vms: 'M3 5h18v6H3zM3 13h18v6H3zM7 8h.01M7 16h.01',
  node: 'M12 2 2 7l10 5 10-5zM2 17l10 5 10-5M2 12l10 5 10-5',
  home: 'M3 11l9-8 9 8M6 9v11h12V9',
  settings: 'M4 6h16M4 12h16M4 18h16M8 4v4M16 10v4M11 16v4',
  ok: 'M4 12.5l5.5 5.5L20 7',
  warn: 'M12 3 2 20h20zM12 10v4M12 17h.01',
  lock: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3',
  open: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 6.8-1.2',
  fan: 'M12 12m-2 0a2 2 0 1 0 4 0a2 2 0 1 0-4 0M12 10c-3-7 5-8 4-3-.4 2-2 3-4 5M14 12c7-3 8 5 3 4-2-.4-3-2-5-4M12 14c3 7-5 8-4 3 .4-2 2-3 4-5M10 12c-7 3-8-5-3-4 2 .4 3 2 5 4',
  back: 'M14 6l-6 6 6 6',
  clock: 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M12 7v5l3.5 2',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
};

export const icon = (name, size) =>
  s('svg', { class: 'ic', viewBox: '0 0 24 24', 'aria-hidden': 'true', style: size ? { width: `${size}px`, height: `${size}px` } : null },
    s('path', { d: PATHS[name] || '' }));

// ----------------------------------------------------------------- colours
// Value colours are mixed along the colour wheel at full saturation, so no step
// between green and red turns grey or olive.

export const isHex = (text) => /^#[0-9a-f]{6}$/i.test(text || '');
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

export function luminance(hex) {
  const [r, g, b] = rgb(hex).map((v) => ((v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a, b) {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

function toHsl(hex) {
  const [r, g, b] = rgb(hex).map((v) => v / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min, l = (max + min) / 2;
  let hue = 0;
  if (d) hue = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [hue * 60, d ? d / (1 - Math.abs(2 * l - 1)) : 0, l];
}

function toHex(hue, sat, light) {
  return '#' + [0, 8, 4].map((n) => {
    const k = (n + hue / 30) % 12;
    const v = light - sat * Math.min(light, 1 - light) * Math.max(-1, Math.min(k - 3, 9 - k, 1));
    return Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16).padStart(2, '0');
  }).join('');
}

function mix(a, b, t) {
  const x = toHsl(a), y = toHsl(b);
  let d = y[0] - x[0];
  if (d > 180) d -= 360;
  if (d < -180) d += 360;
  return toHex((x[0] + d * t + 360) % 360, x[1] + (y[1] - x[1]) * t, x[2] + (y[2] - x[2]) * t);
}

/** The nearest shade of `hex` that is readable on `ground`. */
export function readable(hex, ground, ratio = 4.5) {
  const up = luminance(ground) < 0.4, [hue, sat, light] = toHsl(hex);
  let colour = hex;
  for (let i = 1; i <= 60 && contrast(colour, ground) < ratio; i++) {
    colour = toHex(hue, sat, up ? light + (1 - light) * i / 60 : light * (1 - i / 60));
  }
  return colour;
}

export function stopColour(stops, value) {
  if (value <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    const [a, ca] = stops[i - 1], [b, cb] = stops[i];
    if (value <= b) return b === a ? cb : mix(ca, cb, (value - a) / (b - a));
  }
  return stops[stops.length - 1][1];
}

export const USAGE_STOPS = [[0, '#00cc50'], [55, '#ffc400'], [75, '#ff8800'], [90, '#ff2a1f']];
export const TEMP_STOPS = [[30, '#00cc50'], [50, '#ffc400'], [65, '#ff8800'], [80, '#ff2a1f']];
export const ACCENTS = [
  ['#0a84ff', 'Blue'], ['#00c8e6', 'Cyan'], ['#00cc50', 'Green'], ['#ffc400', 'Yellow'], ['#ff8800', 'Orange'],
  ['#ff2a1f', 'Red'], ['#ff2d95', 'Pink'], ['#a033ff', 'Purple'], ['#9a9a9a', 'Grey']];

const WHITE = '#f0f0f0', BLACK = '#2c2c2c';
const look = { surface: 'auto', accent: ACCENTS[0][0], dials: 'value', usage: USAGE_STOPS, temp: TEMP_STOPS };

/** Apply the appearance: {surface: auto|light|dark, accent, dials: value|accent, usage, temp}. */
export function setLook(next, root = document.documentElement) {
  for (const [key, value] of Object.entries(next || {})) if (value !== undefined && value !== null) look[key] = value;
  if (!isHex(look.accent)) look.accent = ACCENTS[0][0];
  const [hue, sat, light] = toHsl(look.accent), lighter = toHex(hue, sat, Math.min(1, light + 0.05));
  const worst = (ink) => Math.min(contrast(ink, look.accent), contrast(ink, lighter));
  root.style.setProperty('--acc', look.accent);
  root.style.setProperty('--ac2', lighter);
  root.style.setProperty('--at', `light-dark(${readable(look.accent, WHITE)},${readable(look.accent, BLACK)})`);
  root.style.setProperty('--oa', worst('#101216') >= worst('#ffffff') ? '#101216' : '#ffffff');
  root.style.colorScheme = look.surface === 'auto' ? 'light dark' : look.surface;
  return look;
}

/** The colour of a value. `kind` is 'usage' (per cent) or 'temp' (degrees). */
export function valueColour(value, kind = 'usage') {
  if (look.dials !== 'value') return 'var(--acc)';
  return stopColour(kind === 'temp' ? look.temp : look.usage, value);
}

/** The same colour, darkened or lightened until it is readable as text. */
export function valueInk(value, kind = 'usage') {
  if (look.dials !== 'value') return 'var(--at)';
  const colour = stopColour(kind === 'temp' ? look.temp : look.usage, value);
  return `light-dark(${readable(colour, WHITE)},${readable(colour, BLACK)})`;
}

// ----------------------------------------------------------------- numbers

export const isNumber = (value) => typeof value === 'number' && Number.isFinite(value);
export const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
export const whole = (value) => (isNumber(value) ? Math.round(value).toLocaleString('en-US') : '–');
export const degrees = (value, digits = 1) => (isNumber(value) ? `${value.toFixed(digits)}°` : '–');

/** "3 s ago", "4 min ago", "2 h ago". */
export function ago(seconds) {
  if (!isNumber(seconds)) return 'never';
  if (seconds < 90) return `${Math.max(0, Math.round(seconds))} s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

const two = (n) => String(n).padStart(2, '0');
export const clock = (date, hours24 = true) => {
  if (hours24) return `${two(date.getHours())}:${two(date.getMinutes())}`;
  return `${date.getHours() % 12 || 12}:${two(date.getMinutes())} ${date.getHours() < 12 ? 'am' : 'pm'}`;
};
export const day = (date) => `${two(date.getDate())}.${two(date.getMonth() + 1)}.${date.getFullYear()}`;

// -------------------------------------------------------------------- dial

const R = 43;
const polar = (deg, r = R) => [50 + r * Math.cos(deg * Math.PI / 180), 50 + r * Math.sin(deg * Math.PI / 180)];
const ARC = `M${polar(135).join(' ')}A${R} ${R} 0 1 1 ${polar(45).join(' ')}`;

/**
 * A round gauge. `update({value, text, sub, colour, fault, turn})`; value is 0 to 100.
 * With `onturn` it can be set by turning, or with the arrow keys, while `turn` is true.
 */
export function dial({ size = 118, label = '', onturn = null, low = 0 } = {}) {
  const arc = s('path', { class: 'v', pathLength: 100, d: ARC });
  const knob = s('circle', { class: 'kn', r: 6.5, visibility: 'hidden' });
  const text = h('b'), sub = h('small');
  const node = h('div', { class: 'dl', style: { '--d': `${size}px` } },
    h('div', { class: 'o' }), s('svg', { viewBox: '0 0 100 100', 'aria-hidden': 'true' }, arc, knob),
    h('div', { class: 'c' }, text, sub));
  let now = {}, turning = false;

  function update(next) {
    now = { ...now, ...next };
    const value = clamp(isNumber(now.value) ? now.value : 0, 0, 100), known = isNumber(now.value);
    arc.style.setProperty('stroke-dasharray', `${known ? Math.max(value, 0.5) : 0} 200`);
    arc.style.setProperty('stroke', now.fault ? 'var(--fault)' : now.colour || valueColour(value));
    arc.style.setProperty('visibility', known ? 'visible' : 'hidden');
    text.textContent = now.text === undefined ? (known ? `${Math.round(value)} %` : '–') : now.text;
    // A long value such as 100 % is written smaller, so that it stays within the round middle.
    const wide = [...text.textContent].reduce((sum, sign) => sum + (/[.,\s]/.test(sign) ? 0.5 : sign === '°' ? 0.7 : sign === '%' ? 1.4 : 1), 0);
    node.style.setProperty('--fit', (wide > 4 ? 3.7 / wide : 1).toFixed(3));
    sub.textContent = now.sub || '';
    sub.hidden = !now.sub;
    const turn = Boolean(onturn && now.turn);
    node.classList.toggle('tu', turn);
    const [x, y] = polar(135 + value * 2.7);
    knob.setAttribute('cx', x); knob.setAttribute('cy', y);
    knob.setAttribute('visibility', turn ? 'visible' : 'hidden');
    if (turn) {
      node.setAttribute('role', 'slider'); node.setAttribute('tabindex', '0');
      node.setAttribute('aria-valuemin', low); node.setAttribute('aria-valuemax', 100);
      node.setAttribute('aria-valuenow', Math.round(value)); node.setAttribute('aria-label', label);
    } else {
      node.removeAttribute('tabindex'); node.setAttribute('role', 'img');
      node.setAttribute('aria-label', `${label} ${text.textContent}`.trim());
      for (const name of ['aria-valuemin', 'aria-valuemax', 'aria-valuenow']) node.removeAttribute(name);
    }
  }
  const set = (value, done) => {
    const v = clamp(Math.round(value), low, 100);
    update({ value: v, text: undefined });
    onturn(v, done);
  };
  const follow = (event, done) => {
    const box = node.getBoundingClientRect();
    let angle = Math.atan2(event.clientY - box.top - box.height / 2, event.clientX - box.left - box.width / 2) * 180 / Math.PI - 135;
    if (angle < 0) angle += 360;
    // The gap at the bottom belongs to the nearer end.
    set(angle > 315 ? 0 : Math.min(100, angle / 2.7), done);
  };
  if (onturn) {
    node.addEventListener('pointerdown', (event) => {
      if (!now.turn) return;
      event.preventDefault(); node.focus(); node.setPointerCapture(event.pointerId); turning = true; follow(event, false);
    });
    node.addEventListener('pointermove', (event) => { if (turning) follow(event, false); });
    for (const name of ['pointerup', 'pointercancel']) {
      node.addEventListener(name, () => { if (turning) { turning = false; onturn(Math.round(now.value), true); } });
    }
    node.addEventListener('keydown', (event) => {
      const step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1, PageUp: 10, PageDown: -10 }[event.key];
      const end = { Home: low, End: 100 }[event.key];
      if (!now.turn || (step === undefined && end === undefined)) return;
      event.preventDefault(); set(end === undefined ? now.value + step : end, true);
    });
  }
  update({});
  return { node, update, get turning() { return turning; } };
}

/** A dial with a name and a line below it. */
export function gauge(options) {
  const d = dial(options), name = h('p'), note = h('small');
  return {
    node: h('div', { class: 'gd' }, d.node, h('div', null, name, note)),
    update({ name: n, note: t, ...rest }) {
      if (n !== undefined) name.textContent = n;
      if (t !== undefined) note.textContent = t;
      d.update(rest);
    },
  };
}

// ------------------------------------------------------------ bars, columns

export function bar(value, colour) {
  const inner = h('i'), node = h('div', { class: 'bar' }, inner);
  const update = (v, c) => {
    inner.style.setProperty('width', `${clamp(isNumber(v) ? v : 0, 0, 100)}%`);
    inner.style.setProperty('visibility', isNumber(v) ? 'visible' : 'hidden');
    inner.style.setProperty('background', c || valueColour(isNumber(v) ? v : 0));
  };
  update(value, colour);
  return { node, update };
}

/** The column of one fan. `update({value, fault, name, note})`. */
export function column({ onpress = null } = {}) {
  const inner = h('i'), track = h('div', { class: 'fdr' }, inner), name = h('b'), note = h('small');
  const node = h(onpress ? 'button' : 'div', { class: 'f', type: onpress ? 'button' : null, onclick: onpress }, track, name, note);
  return {
    node,
    update({ value, fault, name: n, note: t }) {
      track.classList.toggle('bad', Boolean(fault));
      inner.style.setProperty('height', `${clamp(isNumber(value) ? value : 0, 0, 100)}%`);
      inner.style.setProperty('background', fault ? 'var(--fault)' : valueColour(isNumber(value) ? value : 0));
      inner.replaceChildren(fault ? icon('warn') : isNumber(value) ? String(Math.round(value)) : '–');
      name.textContent = n; note.textContent = t; note.classList.toggle('cb', Boolean(fault));
    },
  };
}

// ----------------------------------------------------------------- controls

export const button = (label, onclick, props = {}) =>
  h('button', { type: 'button', onclick, ...props, class: `bt ${props.class || ''}` }, label);

/** One choice out of a few. `items` is [[value, label], ...]. */
export function segment(items, value, onpick, label = '') {
  const buttons = items.map(([v, text]) => h('button', {
    type: 'button', onclick: () => { if (v !== current) { set(v); onpick(v); } },
  }, text));
  let current;
  const node = h('div', { class: 'sgm', role: 'group', 'aria-label': label }, buttons);
  function set(v) {
    current = v;
    buttons.forEach((b, i) => { const on = items[i][0] === v; b.classList.toggle('cur', on); b.setAttribute('aria-pressed', on); });
  }
  set(value);
  return { node, set, get value() { return current; } };
}

export function toggle(label, note, value, onchange) {
  const mark = h('i');
  const node = h('button', { class: 'swt', type: 'button', role: 'switch', onclick: () => { set(!on); onchange(on); } },
    h('span', null, h('b', null, label), note ? h('small', null, note) : null), mark);
  let on;
  function set(v) { on = Boolean(v); node.setAttribute('aria-checked', on); mark.classList.toggle('on', on); }
  set(value);
  return { node, set };
}

/** A number with minus and plus. `steps` may be a list of allowed values. */
export function stepper(label, { value, low = 0, high = 100, step = 1, steps = null, text = String }, onchange) {
  const out = h('b', { 'aria-live': 'polite' });
  const change = (d) => {
    if (steps) {
      let i = steps.indexOf(now);
      if (i < 0) i = steps.filter((v) => v < now).length - (d > 0 ? 1 : 0);
      set(steps[clamp(i + d, 0, steps.length - 1)]);
    } else set(clamp(now + d * step, low, high));
    onchange(now);
  };
  const less = h('button', { type: 'button', 'aria-label': `${label}: less`, onclick: () => change(-1) }, icon('minus', 16));
  const more = h('button', { type: 'button', 'aria-label': `${label}: more`, onclick: () => change(1) }, icon('plus', 16));
  let now;
  function set(v) { now = v; out.textContent = text(v); }
  set(value);
  return { node: h('div', { class: 'stq' }, h('span', null, label), less, out, more), set };
}

export const facts = (rows) => rows.map(([name, value]) => h('div', { class: 'kv' }, h('span', null, name), h('b', null, value)));

/** The row of accent colours, an own colour, and ten places for saved ones. */
export function accentPicker({ accent, favourites = [], onpick, onsave }) {
  const node = h('div', { class: 'acp' }), name = h('small');
  let current = accent, saved = favourites.slice(0, 10);
  const pick = (colour) => { current = colour; draw(); onpick(colour); };
  function draw() {
    const known = ACCENTS.find(([c]) => c === current);
    name.textContent = known ? known[1] : `Your own, ${current}`;
    const own = h('input', { type: 'color', value: current, 'aria-label': 'Your own colour', onchange: () => pick(own.value) });
    node.replaceChildren(
      h('div', { class: 'hd' }, 'Accent colour', name),
      h('div', { class: 'sws' }, ACCENTS.map(([c, n]) => h('button', {
        type: 'button', class: c === current ? 'cur' : '', 'aria-label': n, 'aria-pressed': c === current, title: n,
        style: { '--c': c }, onclick: () => pick(c) })),
      h('label', { class: known ? '' : 'cur', title: 'Your own colour' }, own)),
      h('div', { class: 'svd' }, Array.from({ length: 10 }, (_, i) => (saved[i]
        ? h('button', { type: 'button', class: saved[i] === current ? 'cur' : '', style: { '--c': saved[i] },
          'aria-label': `Saved colour ${saved[i]}. Hold to remove`, title: 'Hold to remove', ...hold(() => pick(saved[i]), () => {
            saved.splice(i, 1); draw(); onsave(saved.slice()); }) })
        : h('button', { type: 'button', class: 'e', 'aria-label': 'Save the colour in use', onclick: () => {
          if (!saved.includes(current)) { saved.push(current); draw(); onsave(saved.slice()); } } })))),
      h('small', null, 'Press an empty place to save the colour in use. Hold a saved colour to remove it.'));
  }
  draw();
  return { node, set(next) { current = next.accent; saved = (next.favourites || []).slice(0, 10); draw(); } };
}

function hold(press, long) {
  let timer = null, fired = false;
  const stop = () => { clearTimeout(timer); timer = null; };
  return {
    onpointerdown: () => { fired = false; timer = setTimeout(() => { fired = true; long(); }, 700); },
    onpointerup: stop, onpointerleave: stop, onpointercancel: stop,
    oncontextmenu: (event) => event.preventDefault(),
    onkeydown: (event) => { if (event.key === 'Delete' || event.key === 'Backspace') { event.preventDefault(); long(); } },
    onclick: () => { if (!fired) press(); },
  };
}

/** The colour steps of the dials, each step with its own colour field. */
export function stopRow(label, unit, stops, onchange) {
  return h('div', { class: 'stp' }, h('span', null, label), stops.map(([from, colour], i) => {
    const dot = h('i', { style: { '--c': colour } });
    const field = h('input', { type: 'color', value: colour, 'aria-label': `${label}, colour from ${from}${unit}`, onchange: () => {
      dot.style.setProperty('--c', field.value);
      onchange(stops.map((stop, k) => (k === i ? [stop[0], field.value] : stop)));
    } });
    return h('label', null, dot, `from ${from}${unit}`, field);
  }));
}

// ---------------------------------------------------------- messages, dialogs

let toastTimer;
export function toast(text, bad = false) {
  let node = document.getElementById('toast');
  if (!node) { node = h('div', { id: 'toast', role: 'status' }); document.body.append(node); }
  node.textContent = text; node.classList.toggle('bad', bad); node.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => node.classList.remove('on'), bad ? 7000 : 3200);
}

/** A dialog. `build(close)` returns its content; resolves with what `close` was given. */
export function dialog(build, label) {
  return new Promise((resolve) => {
    let result;
    const node = h('dialog', { class: 'dlg', 'aria-label': label });
    const close = (value) => { result = value; node.close(); };
    node.append(...[build(close)].flat().filter(Boolean));
    node.addEventListener('close', () => { node.remove(); resolve(result); });
    node.addEventListener('click', (event) => { if (event.target === node) close(undefined); });
    document.body.append(node); node.showModal();
  });
}

export const confirmDialog = (title, text, yes, no = 'Cancel') => dialog((close) => [
  h('div', { class: 'hd big' }, title), h('p', null, text),
  h('div', { class: 'chs end' }, button(no, () => close(false)), button(yes, () => close(true), { class: 'go' }))], title);

// --------------------------------------------------------------- the server

export class ServerError extends Error {
  constructor(status, message, body) { super(message); this.status = status; this.body = body || {}; }
}

async function request(method, path, body, timeout = 10000) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), timeout);
  try {
    const answer = await fetch(path, {
      method, signal: stop.signal, credentials: 'same-origin', cache: 'no-store',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = {};
    try { data = await answer.json(); } catch { /* handled through the status */ }
    if (!answer.ok) throw new ServerError(answer.status, data.error || `The program answered with ${answer.status}.`, data);
    return data;
  } catch (error) {
    if (error instanceof ServerError) throw error;
    throw new ServerError(0, error.name === 'AbortError' ? 'The program did not answer in time.' : 'The program cannot be reached.');
  } finally { clearTimeout(timer); }
}

/** Where changes are made, from what the program says about this connection; see `elsewhere` below. */
export const encryptedAddress = (access) => (!access || access.private !== false ? undefined
  : access.secure_port ? `https://${location.hostname}:${access.secure_port}${location.pathname}${location.search}${location.hash}` : null);

/**
 * Reading and changing. A change that needs the key asks for it once and then goes on.
 * `elsewhere()` says where changes are made when this address is not encrypted:
 * undefined here, an address there, null when there is none now.
 * `own()` is tried before the dialog: true when it unlocked, false when it is not to
 * be asked for, undefined when the dialog should ask. `ownKey()` says whether this page has a
 * key of its own; then it is also tried when the program knows no main key (403).
 */
export function server({ keyText, onaccess = () => {}, own = async () => undefined, ownKey = () => false, elsewhere = () => undefined }) {
  let asking = null;
  const showAddress = (address) => dialog((close) => h('div', { class: 'say' },
    h('div', { class: 'hd big' }, icon('lock', 26), 'Changes need the encrypted page'),
    h('p', null, address ? 'This page is not encrypted, so it is only for viewing. The first time, the browser warns about the certificate, because it comes from your own device and not from a public authority. Go on there and enter the key.'
      : 'This page is not encrypted, so it is only for viewing. The encrypted page cannot be reached now; the log of the program says why.'),
    h('div', { class: 'chs' }, button('Only view', () => close(false), { class: 'half' }),
      address ? h('a', { class: 'bt go', href: address, target: window.top === window ? '_self' : '_blank', rel: 'noopener', onclick: () => close(false) }, 'Open it') : null)), 'Changes need the encrypted page');
  const askKey = () => {
    const address = elsewhere();
    if (address !== undefined) return asking ||= showAddress(address).then(() => false).finally(() => { asking = null; });
    asking ||= own().then((done) => (done !== undefined ? done : dialog((close) => {
      const field = h('input', { type: 'password', class: 'fld', autocomplete: 'current-password', 'aria-label': 'Key', autofocus: true });
      const problem = h('small', { class: 'cb', role: 'alert' });
      let remember = true;
      const go = h('button', { class: 'bt go', type: 'submit' }, 'Unlock');
      return h('form', { onsubmit: async (event) => {
        event.preventDefault(); go.disabled = true; problem.textContent = '';
        try { await request('POST', '/api/unlock', { key: field.value, remember }); onaccess(true); close(true); }
        catch (error) { problem.textContent = error.message; field.select(); } finally { go.disabled = false; }
      } },
      h('div', { class: 'hd big' }, icon('lock', 26), 'Unlock changes'),
      h('p', null, keyText), field, problem,
      toggle('Remember this device', '', true, (v) => { remember = v; }).node,
      h('div', { class: 'chs' }, button('Only view', () => close(false), { class: 'half' }), go));
    }, 'Unlock changes'))).finally(() => { asking = null; });
    return asking;
  };
  return {
    get: (path, timeout) => request('GET', path, undefined, timeout),
    async change(method, path, body) {
      if (elsewhere() !== undefined) { await askKey(); throw new ServerError(401, 'Nothing was changed.'); }
      try { return await request(method, path, body === undefined ? {} : body); }
      catch (error) {
        if (error.status !== 401 && !(error.status === 403 && ownKey())) throw error;
        onaccess(false);
        if (!(await askKey())) throw new ServerError(401, 'Nothing was changed.');
        return request(method, path, body === undefined ? {} : body);
      }
    },
    unlock: askKey,
    async lock() { await request('POST', '/api/lock', {}); onaccess(false); },
  };
}

// ------------------------------------------------------------------- charts

/** Twelve colours that can be told apart on both surfaces: blue, orange, violet, green, pink, cyan,
 * yellow, white or black, red, indigo, brown, lime. After that they begin again. */
export const COLOURS = 12;
export const lineColour = (i) => `var(--c${(i % COLOURS) + 1})`;

const STEPS = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800];
function timeMarks(from, to, room) {
  const step = STEPS.find((v) => (to - from) / v <= room) || 604800;
  const shift = new Date(from * 1000).getTimezoneOffset() * 60, marks = [];
  for (let t = Math.ceil((from - shift) / step) * step + shift; t <= to; t += step) marks.push(t);
  return marks.map((t) => {
    const date = new Date(t * 1000);
    return [t, step >= 86400 ? `${two(date.getDate())}.${two(date.getMonth() + 1)}.` : clock(date)];
  });
}

function niceScale(low, high, count = 4) {
  const raw = Math.max(1e-9, (high - low) / count), power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((v) => v * power).find((v) => v >= raw * 0.999);
  const lo = Math.floor(low / step) * step, hi = Math.max(lo + step, Math.ceil(high / step) * step), marks = [];
  for (let v = lo; v <= hi + step / 2; v += step) marks.push(+v.toFixed(6));
  return { lo, hi, marks };
}

/** Charts of one group share the time line: pointing at one reads all, enlarging one enlarges all. */
export function chartGroup() {
  const members = [];
  let span = null;
  return {
    members,
    point(t, x) { for (const m of members) m.point(t, x); },
    zoom(next) { span = next; for (const m of members) m.redraw(); this.onzoom?.(span); },
    get span() { return span; },
    onzoom: null,
  };
}

/**
 * Lines over time. `update({series: [{name, colour, dash, points: [[t, v|null]]}], from, to, gap})`.
 * `low`/`high` fix the scale; otherwise it follows the data. Gaps stay gaps.
 */
export function chart({ label, group = chartGroup(), low = null, high = null, format = String, axis = format, names = true, marks = null, gap = null }) {
  const root = s('svg', { class: 'hst', role: 'img', 'aria-label': label }), tip = h('div', { class: 'tip', hidden: true });
  const node = h('div', { class: 'cht' }, root, tip);
  let data = { series: [], from: 0, to: 1 }, box = null, plot = null, drag = null, margins = '';

  /** The scale and the room for its numbers and for the names. */
  function measure() {
    const W = node.clientWidth, H = node.clientHeight;
    if (W < 40 || H < 30) return null;
    const span = group.span || [data.from, data.to], [from, to] = span[1] > span[0] ? span : [span[0], span[0] + 1];
    const seen = data.series.map((line) => line.points.filter(([t]) => t >= from && t <= to));
    const values = seen.flat().map(([, v]) => v).filter(isNumber);
    const scale = low !== null && high !== null
      ? { lo: low, hi: high, marks: marks || niceScale(low, high).marks }
      : niceScale(low ?? Math.min(...(values.length ? values : [0])), Math.max(...(values.length ? values : [1])), H < 130 ? 2 : 4);
    // Names that do not fit one below the other are left to the buttons above the graph.
    const named = names && data.series.length * 15 <= H - 20;
    const right = named && data.series.length ? Math.min(W * 0.36, 16 + Math.max(...data.series.map((l) => l.name.length)) * 7.2) : 12;
    const texts = scale.marks.map(axis), left = 12 + Math.max(...texts.map((t) => t.length)) * 7.2;
    return { W, H, from, to, seen, values, scale, texts, left, right, named };
  }

  function redraw() {
    const mine = measure();
    if (!mine) return;
    const { W, H, from, to, seen, values, scale, texts, named } = mine;
    // Charts of a group start and end at the same place, so that moments align.
    const all = group.members.map((m) => (m === member ? mine : m.measure())).filter(Boolean);
    const L = Math.max(...all.map((m) => m.left)), room = Math.max(...all.map((m) => m.right));
    margins = `${L} ${room}`;
    plot = { L, R: room, T: 9, B: 22, W, H, from, to, ...scale };
    const x = (t) => L + (t - from) / (to - from) * (W - L - room), y = (v) => plot.T + (1 - (v - scale.lo) / (scale.hi - scale.lo)) * (H - plot.T - plot.B);
    Object.assign(plot, { x, y });
    const out = [];
    scale.marks.forEach((v, i) => out.push(s('path', { class: 'gl', d: `M${L} ${y(v)}H${W - room}` }), s('text', { x: L - 7, y: y(v) + 4, 'text-anchor': 'end' }, texts[i])));
    for (const [t, text] of timeMarks(from, to, Math.max(2, Math.floor((W - L - room) / 76)))) {
      const at = x(t), edge = at > W - 20;
      if (at < L - 1) continue;
      out.push(s('text', { x: edge ? W - 2 : at, y: H - 4, 'text-anchor': edge ? 'end' : 'middle' }, text));
    }
    const ends = [];
    data.series.forEach((line, k) => {
      const points = seen[k], limit = data.gap || gap || Math.max(30, (to - from) / 40);
      let path = '', last = null, end = null;
      for (const [t, v] of points) {
        if (!isNumber(v)) { last = null; continue; }
        path += `${last !== null && t - last <= limit ? 'L' : 'M'}${x(t).toFixed(1)} ${y(clamp(v, scale.lo, scale.hi)).toFixed(1)}`;
        last = t; end = [t, v];
      }
      if (!end) return;
      out.push(s('path', { d: path, class: 'ln', style: { stroke: line.colour }, 'stroke-dasharray': line.dash ? '7 6' : null }));
      const cy = y(clamp(end[1], scale.lo, scale.hi));
      out.push(s('circle', { cx: x(end[0]), cy, r: 4.5, style: { fill: line.colour } }));
      ends.push({ name: line.name, y: cy, colour: line.colour });
    });
    if (named) {
      ends.sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 15);
      for (let i = ends.length - 1, edge = H - plot.B; i >= 0; i--) { ends[i].y = Math.min(ends[i].y, edge); edge = ends[i].y - 15; }
      for (const e of ends) out.push(s('text', { x: W - room + 11, y: e.y + 4, class: 'nm' }, e.name));
    }
    if (!values.length) out.push(s('text', { x: (L + W - room) / 2, y: H / 2, 'text-anchor': 'middle' }, 'No values for this time'));
    box = s('g');
    root.setAttribute('viewBox', `0 0 ${W} ${H}`);
    root.replaceChildren(...out, box);
  }

  function point(t) {
    if (!plot || !box) return;
    if (t === null || drag) { tip.hidden = true; if (!drag) box.replaceChildren(); return; }
    const reach = data.gap || gap || Math.max(30, (plot.to - plot.from) / 40), rows = [];
    let moment = null;
    for (const line of data.series) {
      let best = null;
      for (const p of line.points) if (isNumber(p[1]) && Math.abs(p[0] - t) <= reach && (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t))) best = p;
      if (best) { rows.push([line, best]); moment ??= best[0]; }
    }
    if (!rows.length) { tip.hidden = true; box.replaceChildren(); return; }
    const at = plot.x(clamp(moment, plot.from, plot.to));
    box.replaceChildren(s('path', { class: 'cur', d: `M${at} ${plot.T}V${plot.H - plot.B}` }),
      ...rows.map(([line, p]) => s('circle', { cx: at, cy: plot.y(clamp(p[1], plot.lo, plot.hi)), r: 5, style: { fill: line.colour } })));
    const date = new Date(moment * 1000), far = Date.now() / 1000 - moment > 72000;
    tip.replaceChildren(h('b', null, `${far ? `${day(date)}, ` : ''}${clock(date)}:${two(date.getSeconds())}`),
      ...rows.map(([line, p]) => h('span', null, h('i', { class: 'ky', style: { '--c': line.colour } }), line.name, h('b', null, format(p[1])))));
    tip.style.setProperty('--cols', rows.length > 6 && plot.W > 560 ? 2 : 1);
    tip.hidden = false;
    const width = tip.offsetWidth;
    // A long list reaches out of the graph at the top, not over the page below.
    tip.style.setProperty('top', `${Math.min(8, plot.H - tip.offsetHeight - 4)}px`);
    tip.style.setProperty('left', `${clamp(at + 14 + width > plot.W ? at - width - 14 : at + 14, 0, Math.max(0, plot.W - width))}px`);
  }

  const timeAt = (event) => {
    const r = root.getBoundingClientRect(), px = (event.clientX - r.left) * plot.W / r.width;
    return plot.from + clamp((px - plot.L) / (plot.W - plot.L - plot.R), 0, 1) * (plot.to - plot.from);
  };
  node.addEventListener('pointermove', (event) => {
    if (!plot) return;
    const t = timeAt(event);
    if (drag !== null && Math.abs(event.clientX - drag.px) > 8) {
      const a = plot.x(Math.min(drag.t, t)), b = plot.x(Math.max(drag.t, t));
      tip.hidden = true;
      box.replaceChildren(s('rect', { class: 'sel', x: a, y: plot.T, width: b - a, height: plot.H - plot.T - plot.B }));
    } else if (drag === null) group.point(t);
  });
  node.addEventListener('pointerdown', (event) => {
    if (!plot || event.button) return;
    if (event.pointerType === 'mouse') { drag = { t: timeAt(event), px: event.clientX }; node.setPointerCapture(event.pointerId); } else group.point(timeAt(event));
  });
  node.addEventListener('pointerup', (event) => {
    if (!drag) return;
    const start = drag, t = timeAt(event);
    drag = null;
    if (Math.abs(event.clientX - start.px) > 8 && Math.abs(t - start.t) > 10) group.zoom([Math.min(t, start.t), Math.max(t, start.t)]);
    else group.point(t);
  });
  node.addEventListener('pointercancel', () => { drag = null; });
  node.addEventListener('pointerleave', (event) => { if (!drag && event.pointerType === 'mouse') group.point(null); });
  node.addEventListener('dblclick', () => { if (group.span) group.zoom(null); });

  const member = { redraw, point, measure, get margins() { return margins; } };
  group.members.push(member);
  const watch = new ResizeObserver(redraw);
  watch.observe(node);
  return {
    node, redraw,
    update(next) {
      data = { ...data, ...next }; redraw();
      for (const m of group.members) if (m.margins !== margins) m.redraw();
    },
    remove() { watch.disconnect(); const i = group.members.indexOf(member); if (i >= 0) group.members.splice(i, 1); },
  };
}

// -------------------------------------------------------------- fan curve

export function curveAt(points, t) {
  if (!points.length) return 0;
  if (t <= points[0][0]) return points[0][1];
  for (let i = 1; i < points.length; i++) {
    const [a, b] = points[i - 1], [x, y] = points[i];
    if (t <= x) return x === a ? y : b + (y - b) * (t - a) / (x - a);
  }
  return points[points.length - 1][1];
}

/**
 * A fan curve. `update({points, now: [temperature, duty], limit, editable})`.
 * A point is moved by dragging or, once selected, with the arrow keys.
 */
export function curveEditor({ label = 'Fan curve', from = 20, to = 100, low = 0, onchange = () => {}, onselect = () => {} } = {}) {
  const root = s('svg', { class: 'crs', role: 'group', 'aria-label': label }), node = h('div', { class: 'crv' }, root);
  let state = { points: [], now: null, limit: null, editable: false }, chosen = -1, drag = false, area = null;

  function draw() {
    const W = node.clientWidth, H = node.clientHeight;
    if (W < 60 || H < 50) return;
    const L = 38, Rr = 16, T = 14, B = 24, x = (t) => L + (t - from) / (to - from) * (W - L - Rr), y = (v) => T + (1 - v / 100) * (H - T - B);
    area = { L, R: Rr, T, B, W, H };
    const p = state.points, out = [];
    for (const v of H < 150 ? [0, 50, 100] : [0, 25, 50, 75, 100]) out.push(s('path', { class: 'gl', d: `M${L} ${y(v)}H${W - Rr}` }), s('text', { x: L - 7, y: y(v) + 4, 'text-anchor': 'end' }, String(v)));
    for (let t = from; t <= to; t += 20) out.push(s('text', { x: x(t), y: H - 5, 'text-anchor': 'middle' }, `${t}°`));
    if (isNumber(state.limit) && state.limit < to) {
      const right = state.limit > from + (to - from) * 0.6;
      out.push(s('path', { class: 'lm', d: `M${x(state.limit)} ${T}V${H - B}` }),
        s('text', { class: 'lmt', x: x(state.limit) + (right ? -7 : 7), y: H - B - 9, 'text-anchor': right ? 'end' : 'start' }, `full speed from ${Math.round(state.limit)}°`));
    }
    if (p.length) {
      const line = [[from, p[0][1]], ...p.filter(([t]) => t >= from && t <= to), [to, p[p.length - 1][1]]].map(([t, v]) => `${x(t)} ${y(v)}`).join('L');
      out.push(s('path', { class: 'ar', d: `M${line}L${x(to)} ${y(0)}L${x(from)} ${y(0)}Z` }), s('path', { class: 'cv', d: `M${line}` }));
      if (state.editable) p.forEach(([t, v], i) => out.push(s('circle', {
        class: `pt ${i === chosen ? 'cur' : ''}`, cx: x(clamp(t, from, to)), cy: y(v), r: 9, tabindex: 0, role: 'button', data: { i },
        'aria-label': `Point ${i + 1}: ${Math.round(v)} % at ${Math.round(t)} degrees` })));
    }
    if (state.now && isNumber(state.now[0]) && isNumber(state.now[1])) {
      const [t, d] = state.now, cx = x(clamp(t, from, to)), cy = y(d), right = cx > W - 150;
      out.push(s('circle', { class: 'nw', cx, cy, r: 7 }),
        s('text', { class: 'nm', x: cx + (right ? -13 : 13), y: cy > H - B - 58 ? cy - 14 : cy + 26, 'text-anchor': right ? 'end' : 'start' }, `now ${t.toFixed(1)}° · ${Math.round(d)} %`));
    }
    const focus = root.contains(document.activeElement);
    root.setAttribute('viewBox', `0 0 ${W} ${H}`);
    root.replaceChildren(...out);
    if (focus && chosen >= 0) root.querySelector(`[data-i="${chosen}"]`)?.focus();
  }
  function place(i, t, v) {
    const p = state.points.map((q) => q.slice());
    p[i] = [Math.round(clamp(t, i ? p[i - 1][0] + 1 : from, i < p.length - 1 ? p[i + 1][0] - 1 : to)),
      Math.round(clamp(v, i ? p[i - 1][1] : low, i < p.length - 1 ? p[i + 1][1] : 100))];
    state.points = p; draw(); onchange(p);
  }
  const select = (i) => { chosen = i; draw(); onselect(i); };
  root.addEventListener('pointerdown', (event) => {
    const i = event.target.dataset?.i;
    if (i === undefined || !state.editable) return;
    event.preventDefault(); drag = true; root.setPointerCapture(event.pointerId); select(+i); root.querySelector(`[data-i="${i}"]`)?.focus();
  });
  root.addEventListener('pointermove', (event) => {
    if (!drag || !area) return;
    const r = root.getBoundingClientRect(), px = (event.clientX - r.left) * area.W / r.width, py = (event.clientY - r.top) * area.H / r.height;
    place(chosen, from + (px - area.L) / (area.W - area.L - area.R) * (to - from), (1 - (py - area.T) / (area.H - area.T - area.B)) * 100);
  });
  for (const name of ['pointerup', 'pointercancel']) root.addEventListener(name, () => { drag = false; });
  root.addEventListener('focusin', (event) => { const i = event.target.dataset?.i; if (i !== undefined && +i !== chosen) select(+i); });
  root.addEventListener('keydown', (event) => {
    const move = { ArrowUp: [0, 1], ArrowDown: [0, -1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] }[event.key];
    if (chosen < 0 || !state.editable) return;
    if (move) { event.preventDefault(); const [t, v] = state.points[chosen]; place(chosen, t + move[0], v + move[1]); }
    if (event.key === 'Delete' || event.key === 'Backspace') { event.preventDefault(); api.remove(); }
  });
  const watch = new ResizeObserver(draw);
  watch.observe(node);
  const api = {
    node,
    update(next) { state = { ...state, ...next }; if (chosen >= state.points.length) chosen = -1; if (!drag) draw(); },
    get dragging() { return drag; },
    get chosen() { return chosen; },
    /** A new point in the middle of the widest gap. */
    add() {
      const p = state.points, stops = [[from, p[0]?.[1] ?? 30], ...p, [to, p[p.length - 1]?.[1] ?? 100]];
      let best = 0, at = -1;
      for (let i = 1; i < stops.length; i++) if (stops[i][0] - stops[i - 1][0] > best) { best = stops[i][0] - stops[i - 1][0]; at = i; }
      if (best < 2) return;
      const t = Math.round((stops[at][0] + stops[at - 1][0]) / 2);
      state.points = [...p.slice(0, at - 1), [t, Math.round(curveAt(p, t))], ...p.slice(at - 1)];
      select(at - 1); onchange(state.points);
    },
    remove() {
      if (state.points.length <= 2) return;
      const i = chosen < 0 ? state.points.length - 1 : chosen;
      state.points = state.points.filter((_, k) => k !== i); select(-1); onchange(state.points);
    },
    destroy() { watch.disconnect(); },
  };
  return api;
}
