/* corsair-fanctl web UI.
 *
 * Single page, no build step, no framework. The DOM for the six fan cards is
 * built once; polling only refreshes readouts so that typing in a field or
 * dragging a curve handle is never interrupted by a background update.
 */
'use strict';

const FAN_COUNT = 6;
const POLL_MS = 2000;
const CHART_MS = 5000;
const TMIN = 20, TMAX = 100;          // curve editor temperature domain

// Categorical chart colours. Kept independent of the accent: a series palette
// needs mutual distinguishability, which is a different problem from branding.
// The light set is darkened so the lines stay readable on white.
const PALETTE_DARK = ['#4aa3ff', '#3fb950', '#d29922', '#f85149', '#a371f7',
                      '#39c5cf', '#db6d28', '#db61a2'];
const PALETTE_LIGHT = ['#0969da', '#1a7f37', '#9a6700', '#cf222e', '#8250df',
                       '#1b7c83', '#bc4c00', '#bf3989'];

const ACCENT_PRESETS = [
  ['#4aa3ff', 'Blue'], ['#39c5cf', 'Cyan'], ['#3fb950', 'Green'],
  ['#d29922', 'Amber'], ['#db6d28', 'Orange'], ['#f85149', 'Red'],
  ['#db61a2', 'Pink'], ['#a371f7', 'Purple'],
];
const MAX_FAVORITES = 10;

/* ------------------------------------------------------------------ state */

const state = {
  snapshot: null,
  config: null,        // locally edited copy
  revision: null,      // the saved settings that the copy is based on
  dirty: false,
  cards: new Map(),    // fan index -> refs
  catalogKey: '',
  history: [],
  sensorReadingCells: new Map(),
  hidden: new Set(),   // chart series keys the viewer has switched off
  zoom: null,          // { from, to } while the chart is zoomed into a window
  zoomStack: [],       // the windows to step back out through
  hover: null,         // { x, y } cursor position over the chart, in CSS px
  drag: null,          // { startX, x } while a zoom selection is being dragged
  chartGeom: null,     // the last paint's layout, for turning pixels into time
  paintQueued: false,
};

const HIDDEN_KEY = 'fanctl-hidden-series';

/* Chart visibility is a per-browser convenience, so it lives in localStorage
 * rather than the server-side ui config; storage can be unavailable in
 * private windows, hence the try/catch. */
function loadHidden() {
  try {
    const raw = JSON.parse(localStorage.getItem(HIDDEN_KEY) || '[]');
    state.hidden = new Set(Array.isArray(raw) ? raw : []);
  } catch (_) { state.hidden = new Set(); }
}

function saveHidden() {
  try { localStorage.setItem(HIDDEN_KEY, JSON.stringify([...state.hidden])); } catch (_) { /* optional */ }
}

/** Version 1 kept its password in the browser. It is not needed any more. */
function forgetOldToken() {
  try { localStorage.removeItem('fanctl-token'); } catch (_) { /* optional */ }
  if (location.search) history.replaceState(null, '', location.pathname);
}

async function api(path, options = {}) {
  const request = Object.assign({}, options);
  if (request.method && request.method !== 'GET') {
    request.headers = { 'Content-Type': 'application/json' };
  }
  const response = await fetch(path, request);
  const text = await response.text();
  let payload = null;
  try { payload = text ? JSON.parse(text) : null; } catch (_) { /* non-JSON */ }

  if (response.status === 401 && path !== '/api/unlock') {
    // The first change on this device, or the session has ended.
    if (!await askForKey()) throw new Error('Nothing was changed: the key is needed');
    return api(path, options);
  }
  if (!response.ok) {
    const error = new Error((payload && payload.error) || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

/* -------------------------------------------------------------------- key */

let keyQuestion = null;       // several requests share one question

/** Resolves to true once the key was accepted, to false when cancelled. */
function askForKey() {
  if (keyQuestion) return keyQuestion;
  const dialog = document.getElementById('key-dialog');
  const input = document.getElementById('key-input');
  const problem = document.getElementById('key-error');
  const button = document.getElementById('key-ok');
  let accepted = false;
  input.value = '';
  problem.hidden = true;

  document.getElementById('key-form').onsubmit = async (event) => {
    event.preventDefault();
    button.disabled = true;
    try {
      await api('/api/unlock', {
        method: 'POST',
        body: JSON.stringify({
          key: input.value, remember: document.getElementById('key-remember').checked,
        }),
      });
      accepted = true;
      dialog.close();
    } catch (err) {
      problem.textContent = err.message;
      problem.hidden = false;
      input.select();
    } finally {
      button.disabled = false;
    }
  };
  document.getElementById('key-cancel').onclick = () => dialog.close();
  keyQuestion = new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      input.value = '';
      keyQuestion = null;
      resolve(accepted);
    }, { once: true });
  });
  dialog.showModal();
  input.focus();
  return keyQuestion;
}

/* ----------------------------------------------------------- theme + accent */

const hexOk = (value) => /^#[0-9a-f]{6}$/i.test(value || '');

function toRgb(hex) {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

function mix(hex, other, amount) {
  const a = toRgb(hex), b = toRgb(other);
  const out = a.map((v, i) => Math.round(v * (1 - amount) + b[i] * amount));
  return '#' + out.map((v) => v.toString(16).padStart(2, '0')).join('');
}

const rgba = (hex, alpha) => `rgba(${toRgb(hex).join(',')},${alpha})`;

/** "system" resolves against the OS preference; everything else is literal. */
function effectiveTheme(theme) {
  if (theme === 'light' || theme === 'dark') return theme;
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

function applyTheme(theme) {
  const resolved = effectiveTheme(theme);
  document.documentElement.dataset.theme = resolved;
  applyAccent(state.config ? state.config.ui.accent : '#4aa3ff');
  drawChart();
}

function applyAccent(accent) {
  if (!hexOk(accent)) accent = '#4aa3ff';
  const light = document.documentElement.dataset.theme === 'light';
  const root = document.documentElement.style;

  root.setProperty('--accent', accent);
  // On white, a bright accent has too little contrast for text and for a
  // filled button, so darken it there; on dark it is already legible.
  root.setProperty('--accent-strong', light ? mix(accent, '#000000', 0.28) : accent);
  root.setProperty('--accent-dim',
    light ? mix(accent, '#ffffff', 0.86) : mix(accent, '#0e1116', 0.68));
  root.setProperty('--accent-soft', rgba(accent, light ? 0.14 : 0.12));
  root.setProperty('--accent-glow', rgba(accent, 0.5));
}

function chartPalette() {
  return document.documentElement.dataset.theme === 'light'
    ? PALETTE_LIGHT : PALETTE_DARK;
}

/** Save one section at once. It cannot undo what others have changed, because
 *  the server leaves everything else alone; so when the settings have changed
 *  in the meantime, it is simply sent again for the new ones. */
async function savePart(changes) {
  let base = state.snapshot.revision;
  for (let attempt = 1; ; attempt++) {
    try {
      const saved = await api('/api/config', {
        method: 'PUT', body: JSON.stringify(Object.assign({}, changes, { revision: base })),
      });
      // Unsaved changes on this page stay based on what they were based on.
      if (state.revision === base) state.revision = saved.revision;
      state.snapshot.revision = saved.revision;
      return;
    } catch (err) {
      if (err.status !== 409 || attempt === 3) throw err;
      base = (await api('/api/config')).revision;
    }
  }
}

async function saveUi(changes) {
  Object.assign(state.config.ui, changes);
  try {
    await savePart({ ui: changes });
  } catch (err) {
    toast(err.message, true);
  }
}

/* ------------------------------------------------------------------ utils */

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const deepCopy = (value) => JSON.parse(JSON.stringify(value));
const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    // Not as an attribute: the content policy forbids styles in the markup.
    else if (key === 'style') node.style.cssText = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined) node.setAttribute(key, value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
};

/** Show a number with a small unit behind it. */
function showValue(node, value, unit) {
  if (value === null) node.replaceChildren('—');
  else node.replaceChildren(value, el('small', { text: unit }));
}

let toastTimer = null;
function toast(message, isError = false) {
  const node = document.getElementById('toast');
  node.textContent = message;
  node.classList.toggle('error', isError);
  node.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove('show'), 2600);
}

function markDirty() {
  state.dirty = true;
  document.getElementById('btn-apply').disabled = false;
  document.getElementById('btn-revert').disabled = false;
}

function clearDirty() {
  state.dirty = false;
  document.getElementById('btn-apply').disabled = true;
  document.getElementById('btn-revert').disabled = true;
}

function fanConfig(index) {
  return state.config.fans.find((f) => f.index === index);
}

/* ----------------------------------------------------------- curve editor */

class CurveEditor {
  constructor(fanIndex, onChange) {
    this.fanIndex = fanIndex;
    this.onChange = onChange;
    this.width = 400;
    this.height = 190;
    this.pad = { l: 28, r: 10, t: 10, b: 22 };
    this.drag = null;
    this.selected = null;      // the point that the button removes

    this.svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    this.svg.setAttribute('viewBox', `0 0 ${this.width} ${this.height}`);
    this.svg.addEventListener('pointerdown', (e) => this.onPointerDown(e));
    this.svg.addEventListener('pointermove', (e) => this.onPointerMove(e));
    this.svg.addEventListener('pointerup', (e) => this.onPointerUp(e));
    this.svg.addEventListener('pointercancel', (e) => this.onPointerUp(e));
    this.svg.addEventListener('contextmenu', (e) => e.preventDefault());

    this.now = null;
  }

  get points() { return fanConfig(this.fanIndex).curve; }

  x(temp) {
    const inner = this.width - this.pad.l - this.pad.r;
    return this.pad.l + ((temp - TMIN) / (TMAX - TMIN)) * inner;
  }

  y(duty) {
    const inner = this.height - this.pad.t - this.pad.b;
    return this.height - this.pad.b - (duty / 100) * inner;
  }

  invert(clientX, clientY) {
    const rect = this.svg.getBoundingClientRect();
    const sx = ((clientX - rect.left) / rect.width) * this.width;
    const sy = ((clientY - rect.top) / rect.height) * this.height;
    const inner = this.width - this.pad.l - this.pad.r;
    const innerY = this.height - this.pad.t - this.pad.b;
    return {
      temp: clamp(TMIN + ((sx - this.pad.l) / inner) * (TMAX - TMIN), TMIN, TMAX),
      duty: clamp(((this.height - this.pad.b - sy) / innerY) * 100, 0, 100),
    };
  }

  /* -- interaction -- */

  onPointerDown(event) {
    const handleIndex = event.target.dataset ? event.target.dataset.point : undefined;
    if (handleIndex !== undefined) {
      if (event.button === 2 || event.ctrlKey) {
        this.removePoint(Number(handleIndex));
        return;
      }
      this.drag = Number(handleIndex);
      this.select(this.drag);
      // Capture keeps the drag alive if the cursor leaves the small SVG box.
      try { this.svg.setPointerCapture(event.pointerId); } catch (_) { /* optional */ }
      event.target.classList.add('dragging');
      return;
    }
    if (event.button !== 0) return;

    // Clicking empty canvas inserts a point where you clicked.
    const { temp, duty } = this.invert(event.clientX, event.clientY);
    const points = this.points;
    points.push([Math.round(temp), Math.round(duty)]);
    points.sort((a, b) => a[0] - b[0]);
    this.select(null);
    this.commit();
  }

  select(index) {
    this.selected = index;
    this.svg.querySelectorAll('.handle').forEach((node, i) => {
      node.classList.toggle('selected', i === index);
    });
    if (this.onSelect) this.onSelect(index);
  }

  /** The button for screens without a mouse: a point in the widest gap. */
  addPoint() {
    const points = this.points;
    const edges = [[TMIN, points[0][1]], ...points, [TMAX, points[points.length - 1][1]]];
    let widest = 1;
    for (let i = 2; i < edges.length; i++) {
      if (edges[i][0] - edges[i - 1][0] > edges[widest][0] - edges[widest - 1][0]) widest = i;
    }
    const [a, b] = [edges[widest - 1], edges[widest]];
    if (b[0] - a[0] < 2 || points.length >= 24) { toast('There is no room for another point', true); return; }
    points.splice(widest - 1, 0, [Math.round((a[0] + b[0]) / 2), Math.round((a[1] + b[1]) / 2)]);
    this.commit();
    this.select(widest - 1);
  }

  onPointerMove(event) {
    if (this.drag === null) return;
    const points = this.points;
    const { temp, duty } = this.invert(event.clientX, event.clientY);

    // Keep points ordered by pinning each one between its neighbours.
    const lower = this.drag > 0 ? points[this.drag - 1][0] + 1 : TMIN;
    const upper = this.drag < points.length - 1 ? points[this.drag + 1][0] - 1 : TMAX;
    points[this.drag] = [
      clamp(Math.round(temp), Math.min(lower, upper), Math.max(lower, upper)),
      Math.round(duty),
    ];
    this.render();
    markDirty();
  }

  onPointerUp(event) {
    if (this.drag === null) return;
    const moved = this.drag;
    this.drag = null;
    this.svg.querySelectorAll('.dragging').forEach((n) => n.classList.remove('dragging'));
    try { this.svg.releasePointerCapture(event.pointerId); } catch (_) { /* already gone */ }
    this.commit();
    this.select(moved);
  }

  removePoint(index) {
    const points = this.points;
    if (points.length <= 2) {
      toast('A curve needs at least two points', true);
      return;
    }
    points.splice(index, 1);
    this.select(null);
    this.commit();
  }

  commit() {
    this.render();
    markDirty();
    if (this.onChange) this.onChange();
  }

  setNow(temp, duty) {
    this.now = (temp === null || temp === undefined) ? null : { temp, duty };
    this.render();
  }

  /* -- drawing -- */

  render() {
    const ns = 'http://www.w3.org/2000/svg';
    const make = (tag, attrs) => {
      const node = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      return node;
    };
    while (this.svg.firstChild) this.svg.removeChild(this.svg.firstChild);

    for (let duty = 0; duty <= 100; duty += 25) {
      const y = this.y(duty);
      this.svg.append(make('line', {
        class: 'grid-line', x1: this.pad.l, x2: this.width - this.pad.r, y1: y, y2: y,
      }));
      const label = make('text', { class: 'axis-text', x: this.pad.l - 5, y: y + 3, 'text-anchor': 'end' });
      label.textContent = duty;
      this.svg.append(label);
    }
    for (let temp = TMIN; temp <= TMAX; temp += 20) {
      const x = this.x(temp);
      this.svg.append(make('line', {
        class: 'grid-line', x1: x, x2: x, y1: this.pad.t, y2: this.height - this.pad.b,
      }));
      const label = make('text', {
        class: 'axis-text', x, y: this.height - this.pad.b + 11, 'text-anchor': 'middle',
      });
      label.textContent = `${temp}°`;
      this.svg.append(label);
    }

    const points = this.points;
    // Extend the polyline flat to both edges: that is exactly how the daemon
    // clamps outside the first and last point.
    const path = [[TMIN, points[0][1]], ...points, [TMAX, points[points.length - 1][1]]];
    const coords = path.map((p) => `${this.x(p[0])},${this.y(p[1])}`).join(' ');

    this.svg.append(make('polygon', {
      class: 'curve-fill',
      points: `${this.x(TMIN)},${this.y(0)} ${coords} ${this.x(TMAX)},${this.y(0)}`,
    }));
    this.svg.append(make('polyline', { class: 'curve-line', points: coords }));

    if (this.now) {
      const x = this.x(clamp(this.now.temp, TMIN, TMAX));
      this.svg.append(make('line', {
        class: 'now-line', x1: x, x2: x, y1: this.pad.t, y2: this.height - this.pad.b,
      }));
      this.svg.append(make('circle', {
        class: 'now-dot', cx: x, cy: this.y(clamp(this.now.duty, 0, 100)), r: 3.5,
      }));
    }

    points.forEach((point, index) => {
      const place = { cx: this.x(point[0]), cy: this.y(point[1]) };
      const handle = make('circle', {
        class: index === this.selected ? 'handle selected' : 'handle', r: 5.5, ...place,
      });
      // An invisible circle on top gives a finger something to hold.
      const reach = make('circle', { class: 'reach', r: 14, ...place });
      reach.dataset.point = index;
      this.svg.append(handle, reach);
    });
  }
}

/* Why each channel sits where it does: [label, css class]. */
const REASONS = {
  curve: ['following curve', ''],
  fixed: ['fixed duty', ''],
  off: ['off', ''],
  stopped: ['stopped (below threshold)', ''],
  disabled: ['not controlled', ''],
  test: ['fan test', 'warn'],
  manual: ['manual speed', 'warn'],
  raised: ['faster: another fan has stopped', 'warn'],
  stalled: ['has stopped', 'bad'],
  starting: ['starting…', ''],
  'no-sensors': ['no sensor selected → failsafe', 'warn'],
  'sensors-unavailable': ['sensor missing → not slower', 'bad'],
  emergency: ['too hot → full speed', 'bad'],
};

/* -------------------------------------------------------------- fan cards */

function buildFanCard(index) {
  const refs = {};
  const card = el('div', { class: 'card' });

  refs.name = el('input', {
    class: 'name', type: 'text', oninput: () => { fanConfig(index).name = refs.name.value; markDirty(); },
  });
  refs.type = el('span', { class: 'tag', text: '—' });
  refs.reason = el('span', { class: 'tag', text: '—' });
  card.append(el('div', { class: 'card-head' }, refs.name, refs.type, refs.reason));
  refs.note = el('p', { class: 'banner inline', hidden: 'hidden' });
  card.append(refs.note);

  refs.rpm = el('div', { class: 'value', text: '—' });
  refs.dutyValue = el('div', { class: 'value', text: '—' });
  refs.temp = el('div', { class: 'value', text: '—' });
  card.append(el('div', { class: 'readouts' },
    el('div', { class: 'readout' }, refs.rpm, el('div', { class: 'label', text: 'speed' })),
    el('div', { class: 'readout' }, refs.dutyValue, el('div', { class: 'label', text: 'duty' })),
    el('div', { class: 'readout' }, refs.temp, el('div', { class: 'label', text: 'control temp' })),
  ));

  refs.dutyBar = el('div');
  card.append(el('div', { class: 'duty-bar' }, refs.dutyBar));

  refs.mode = el('select', {
    onchange: () => { fanConfig(index).mode = refs.mode.value; markDirty(); syncCard(index); },
  });
  for (const [value, label] of [['curve', 'Curve'], ['fixed', 'Fixed'], ['off', 'Off']]) {
    refs.mode.append(el('option', { value, text: label }));
  }
  refs.enabled = el('input', {
    type: 'checkbox',
    onchange: () => { fanConfig(index).enabled = refs.enabled.checked; markDirty(); },
  });
  refs.identify = el('button', {
    text: 'Identify',
    onclick: async () => {
      try {
        await api(`/api/identify/${index}`, {
          method: 'POST', body: JSON.stringify({ duty: 100, seconds: 5 }),
        });
        toast(`Fan ${index} at 100% for 5 s`);
      } catch (err) { toast(err.message, true); }
    },
  });
  card.append(el('div', { class: 'row' },
    el('div', { class: 'field' }, el('label', { text: 'Mode' }), refs.mode),
    el('div', { class: 'field' }, el('label', { text: 'Controlled' }),
      el('label', {}, refs.enabled, document.createTextNode(' enabled'))),
    el('div', { class: 'field fit' }, refs.identify),
  ));

  refs.fixedRow = el('div', { class: 'row' });
  refs.fixedDuty = el('input', {
    type: 'range', min: '0', max: '100', step: '1',
    oninput: () => {
      fanConfig(index).fixed_duty = Number(refs.fixedDuty.value);
      refs.fixedLabel.textContent = `${refs.fixedDuty.value}%`;
      markDirty();
    },
  });
  refs.fixedLabel = el('span', { class: 'tag', text: '0%' });
  refs.fixedRow.append(
    el('div', { class: 'field' }, el('label', { text: 'Fixed duty' }), refs.fixedDuty),
    refs.fixedLabel,
  );
  card.append(refs.fixedRow);

  refs.curveWrap = el('div', { class: 'curve' });
  refs.editor = new CurveEditor(index, null);
  refs.curveWrap.append(refs.editor.svg);
  refs.addPoint = el('button', {
    type: 'button', class: 'curve-add', text: 'Add point', onclick: () => refs.editor.addPoint(),
  });
  refs.removePoint = el('button', {
    type: 'button', class: 'curve-remove', text: 'Remove point', disabled: 'disabled',
    onclick: () => refs.editor.removePoint(refs.editor.selected),
  });
  refs.pointText = el('span', { class: 'muted-note' });
  refs.editor.onSelect = (at) => {
    refs.removePoint.disabled = at === null;
    const point = at === null ? null : fanConfig(index).curve[at];
    refs.pointText.textContent = point ? `${point[0]}° → ${point[1]} %` : '';
  };
  refs.curveWrap.append(
    el('div', { class: 'curve-buttons' }, refs.addPoint, refs.removePoint, refs.pointText),
    el('div', {
      class: 'curve-help',
      text: 'Drag a point to move it. Touch or click a point to select it.',
    }));
  card.append(refs.curveWrap);

  refs.sensors = el('div', { class: 'sensor-list' });
  refs.mix = el('select', {
    onchange: () => { fanConfig(index).mix = refs.mix.value; markDirty(); },
  });
  for (const [value, label] of [['max', 'Hottest'], ['avg', 'Average'], ['min', 'Coolest']]) {
    refs.mix.append(el('option', { value, text: label }));
  }
  refs.sensorBlock = el('div', {},
    el('div', { class: 'row' },
      el('div', { class: 'field' }, el('label', { text: 'Temperature sources' }), refs.sensors),
    ),
    el('div', { class: 'row' },
      el('div', { class: 'field' }, el('label', { text: 'When several are selected, follow the' }), refs.mix),
    ),
  );
  card.append(refs.sensorBlock);

  const numberField = (key, label, attrs) => {
    const input = el('input', Object.assign({ type: 'number' }, attrs, {
      oninput: () => {
        const value = input.value === '' ? null : Number(input.value);
        fanConfig(index)[key] = value;
        markDirty();
      },
    }));
    refs[key] = input;
    return el('div', { class: 'field' }, el('label', { text: label }), input);
  };

  refs.force_mode = el('select', {
    onchange: () => {
      fanConfig(index).force_mode = refs.force_mode.value || null;
      markDirty();
    },
  });
  for (const [value, label] of [
    ['', 'Auto-detect'], ['dc', 'DC — 3-pin or 2-wire'], ['pwm', 'PWM — 4-pin'],
  ]) {
    refs.force_mode.append(el('option', { value, text: label }));
  }

  refs.two_wire = el('input', {
    type: 'checkbox',
    onchange: () => { fanConfig(index).two_wire = refs.two_wire.checked; markDirty(); },
  });

  const advanced = el('details', { class: 'advanced' }, el('summary', { text: 'Advanced' }));
  advanced.append(
    el('div', { class: 'row' },
      el('div', { class: 'field' }, el('label', { text: 'Fan type' }), refs.force_mode),
      el('div', { class: 'field' }, el('p', {
        class: 'hint-text',
        text: 'Override only if a fan is not detected.',
      })),
    ),
    el('div', { class: 'row' },
      el('div', { class: 'field' }, el('label', {}, refs.two_wire, document.createTextNode(
        ' 2-wire fan: it has no speed signal, so do not report it as stopped'))),
    ),
    el('div', { class: 'row' },
      numberField('min_duty', 'Min duty %', { min: '0', max: '100', step: '1' }),
      numberField('max_duty', 'Max duty %', { min: '0', max: '100', step: '1' }),
      numberField('stop_below', 'Stop below °C', { step: '1', placeholder: 'never' }),
    ),
    el('div', { class: 'row' },
      numberField('hysteresis', 'Hysteresis °C', { min: '0', max: '20', step: '0.5' }),
      numberField('ramp_up', 'Ramp up %/s', { min: '0.5', max: '100', step: '0.5' }),
      numberField('ramp_down', 'Ramp down %/s', { min: '0.5', max: '100', step: '0.5' }),
    ),
    el('div', { class: 'row' },
      numberField('spin_up_duty', 'Spin-up duty %', { min: '0', max: '100', step: '1' }),
      numberField('spin_up_ms', 'Spin-up time ms', { min: '0', max: '5000', step: '50' }),
    ),
  );
  card.append(advanced);

  refs.card = card;
  state.cards.set(index, refs);
  return card;
}

function renderSensorList(index) {
  const refs = state.cards.get(index);
  const fan = fanConfig(index);
  const catalog = (state.snapshot && state.snapshot.sensors) || [];
  refs.sensors.replaceChildren();

  if (!catalog.length) {
    refs.sensors.append(el('div', { class: 'empty', text: 'No temperature sensors detected yet.' }));
    return;
  }

  refs.sensorReadings = new Map();
  // Selected sources first, so a fan's bindings are visible without scrolling
  // the list. Only re-sorted on load/apply, never mid-click.
  const chosen = new Set(fan.sensors);
  const ordered = [...catalog.filter((s) => chosen.has(s.id)),
                   ...catalog.filter((s) => !chosen.has(s.id))];
  for (const sensor of ordered) {
    const checkbox = el('input', {
      type: 'checkbox',
      onchange: () => {
        const selected = new Set(fanConfig(index).sensors);
        if (checkbox.checked) selected.add(sensor.id); else selected.delete(sensor.id);
        fanConfig(index).sensors = catalog.filter((s) => selected.has(s.id)).map((s) => s.id);
        markDirty();
      },
    });
    checkbox.checked = fan.sensors.includes(sensor.id);
    const reading = el('span', { class: 'reading', text: '—' });
    refs.sensorReadings.set(sensor.id, reading);
    refs.sensors.append(el('label', {}, checkbox, document.createTextNode(sensor.label), reading));
  }
}

function syncCard(index) {
  const refs = state.cards.get(index);
  const fan = fanConfig(index);

  refs.name.value = fan.name;
  refs.mode.value = fan.mode;
  refs.enabled.checked = fan.enabled;
  refs.fixedDuty.value = fan.fixed_duty;
  refs.fixedLabel.textContent = `${fan.fixed_duty}%`;
  refs.mix.value = fan.mix;

  for (const key of ['min_duty', 'max_duty', 'hysteresis', 'ramp_up', 'ramp_down',
                     'spin_up_duty', 'spin_up_ms']) {
    refs[key].value = fan[key];
  }
  refs.force_mode.value = fan.force_mode || '';
  refs.two_wire.checked = fan.two_wire;
  refs.stop_below.value = fan.stop_below === null ? '' : fan.stop_below;

  refs.curveWrap.hidden = fan.mode !== 'curve';
  refs.sensorBlock.hidden = fan.mode !== 'curve';
  refs.fixedRow.hidden = fan.mode !== 'fixed';
  refs.editor.select(null);
  refs.editor.render();
}

/* ------------------------------------------------------------ live update */

function updateLive(snapshot) {
  const dot = document.getElementById('conn-dot');
  const text = document.getElementById('conn-text');
  dot.className = `dot ${snapshot.connected ? 'on' : 'off'}`;
  if (snapshot.connected && snapshot.device) {
    const device = snapshot.device;
    text.textContent = `${device.device} · ${device.backend}` +
      (device.firmware ? ` · fw ${device.firmware}` : '') +
      (snapshot.version ? ` · v${snapshot.version}` : '');
  } else {
    text.textContent = 'device not connected';
  }

  const banner = document.getElementById('banner');
  // An alarm says it in full; the two other fields are for what is no alarm.
  const notice = snapshot.alarms.map((alarm) => alarm.text).join('\n')
    || snapshot.error || snapshot.warning;
  banner.hidden = !notice;
  if (notice) banner.textContent = notice;

  const rails = document.getElementById('rails');
  rails.replaceChildren(...Object.entries(snapshot.volts || {})
    .map(([rail, value]) => el('span', { text: `${rail} ${value.toFixed(2)} V` })));

  const deviceFans = new Map(
    ((snapshot.device && snapshot.device.fans) || []).map((f) => [f.index, f]));

  for (const fanState of snapshot.fans) {
    const refs = state.cards.get(fanState.index);
    if (!refs) continue;
    const info = deviceFans.get(fanState.index);
    const connected = info ? info.connected : false;

    refs.card.classList.toggle('disconnected', !connected);
    refs.type.textContent = !connected ? 'not connected'
      : fanState.two_wire ? '2-wire fan' : (info.type || 'connected');
    refs.type.className = info && info.note ? 'tag bad' : 'tag';
    refs.type.title = (info && info.note) || '';
    refs.note.textContent = (info && info.note) || '';
    refs.note.hidden = !(info && info.note);

    const [reasonText, reasonClass] = REASONS[fanState.reason] || [fanState.reason, ''];
    refs.reason.textContent = reasonText;
    refs.reason.className = `tag ${reasonClass}`;

    showValue(refs.rpm, fanState.rpm === undefined ? null : fanState.rpm, ' rpm');
    showValue(refs.dutyValue, fanState.duty.toFixed(0), '%');
    showValue(refs.temp,
      fanState.control_temp === null ? null : fanState.control_temp.toFixed(1), '°C');
    refs.dutyBar.style.width = `${fanState.duty}%`;

    refs.editor.setNow(fanState.control_temp, fanState.duty);

    if (refs.sensorReadings) {
      for (const [id, node] of refs.sensorReadings) {
        const value = snapshot.temps[id];
        node.textContent = value === undefined ? '—' : `${value.toFixed(1)}°`;
      }
    }
  }
}

/* ---------------------------------------------------------------- storage */

function tempClass(drive) {
  const limit = state.snapshot.limits.drive;
  if (drive.temperature === null) return '';
  if (drive.temperature >= limit.full) return 'hot';
  if (drive.temperature >= limit.warn) return 'warm';
  return '';
}

function controllerChipClass(temp) {
  const limit = state.snapshot.limits.controller;
  if (temp === null || temp === undefined) return 'chip';
  if (temp >= limit.full) return 'chip hot';
  if (temp >= limit.warn) return 'chip warm';
  return 'chip';
}

function updateController(storage) {
  const strip = document.getElementById('controller-strip');
  const info = storage.controller;
  const sensors = (info && info.sensors) || [];

  if (!sensors.length) {
    strip.hidden = true;
    return;
  }
  strip.hidden = false;

  const name = document.getElementById('controller-name');
  name.textContent = info.model || 'Controller';
  name.title = info.firmware ? `firmware ${info.firmware}` : '';

  document.getElementById('controller-chips').replaceChildren(
    ...sensors.map((sensor) => {
      const chip = el('span', { class: controllerChipClass(sensor.temperature) });
      chip.append(el('span', { class: 'where', text: sensor.label }));
      chip.append(el('span', {
        class: 'reading',
        text: sensor.temperature === null ? '—' : `${sensor.temperature.toFixed(0)}°`,
      }));
      if (sensor.temperature_max !== null && sensor.temperature_max !== undefined) {
        chip.append(el('span', {
          class: 'peak', text: `peak ${sensor.temperature_max.toFixed(0)}°`,
        }));
      }
      return chip;
    }));
}

function updateStorage(storage) {
  const card = document.getElementById('storage-card');
  if (!storage || !storage.enabled) { card.hidden = true; return; }
  card.hidden = false;

  updateController(storage);

  // A controller-report failure must not read as "storage is broken": the drive
  // temperatures below it are still live.
  const errorNode = document.getElementById('storage-error');
  const problem = storage.error
    || (storage.controller_error ? `Controller temperatures: ${storage.controller_error}` : null);
  errorNode.hidden = !problem;
  if (problem) errorNode.textContent = problem;

  const stateTag = document.getElementById('storage-state');
  const drives = storage.drives || [];
  if (storage.error && !drives.length) {
    stateTag.textContent = 'unavailable';
    stateTag.className = 'tag bad';
  } else if (storage.stale) {
    stateTag.textContent = 'old values → fans not slower';
    stateTag.className = 'tag bad';
  } else {
    stateTag.textContent = `${drives.length} drive${drives.length === 1 ? '' : 's'}`;
    stateTag.className = 'tag';
  }

  const age = storage.age === null || storage.age === undefined
    ? 'never polled'
    : `updated ${Math.round(storage.age)}s ago`;
  document.getElementById('storage-age').textContent =
    storage.command ? `${storage.command} · ${age}` : age;

  const body = document.querySelector('#disks tbody');
  body.replaceChildren(...drives.map((drive) => {
    const cell = (value, cls) => el('td', cls ? { class: cls } : {},
      document.createTextNode(value === null || value === undefined ? '—' : String(value)));

    const life = drive.usage_remaining;
    const lifeCell = el('td', { class: 'num' });
    if (life === null || life === undefined) {
      lifeCell.textContent = '—';
    } else {
      lifeCell.append(document.createTextNode(`${life.toFixed(0)}%`));
      const bar = el('div', { class: 'bar' });
      bar.append(el('i', { class: life < 20 ? 'low' : '', style: `width:${clamp(life, 0, 100)}%` }));
      lifeCell.append(bar);
    }

    const health = drive.smart_warning
      ? el('span', { class: 'tag bad', text: 'S.M.A.R.T.' })
      : el('span', { class: 'dim', text: drive.last_failure || 'ok' });

    return el('tr', {},
      cell(drive.slot === null ? `${drive.channel}:${drive.device}` : drive.slot),
      cell(drive.path, 'dim'),
      cell(drive.model, 'dim'),
      cell(drive.serial, 'dim'),
      el('td', { class: `num temp ${tempClass(drive)}` },
         document.createTextNode(drive.temperature === null ? '—' : `${drive.temperature.toFixed(0)}°`)),
      cell(drive.temperature_max === null ? null : `${drive.temperature_max.toFixed(0)}°`, 'num dim'),
      cell(drive.temperature_threshold === null ? null : `${drive.temperature_threshold.toFixed(0)}°`, 'num dim'),
      lifeCell,
      cell(drive.power_on_hours === null ? null : drive.power_on_hours.toFixed(0), 'num dim'),
      el('td', {}, health),
    );
  }));
}

/* ----------------------------------------------------------------- charts */

function seriesForChart() {
  const sensorIds = new Set();
  // Every mode, not just `curve`. A channel switched to fixed still reads its
  // sensors and still shows a control temperature, so dropping it from the
  // chart made the trace vanish for no reason the user could see.
  for (const fan of state.config.fans) {
    fan.sensors.forEach((id) => sensorIds.add(id));
  }
  // Plus anything picked explicitly in the Sensors dialog, which is how a
  // sensor no fan uses gets onto the graph.
  (state.config.ui.chart_sensors || []).forEach((id) => sensorIds.add(id));
  const labels = new Map(
    ((state.snapshot && state.snapshot.sensors) || []).map((s) => [s.id, s.label]));

  const series = [];
  let color = 0;
  for (const id of sensorIds) {
    series.push({
      key: id, label: labels.get(id) || id, kind: 'temp',
      color: chartPalette()[color++ % chartPalette().length],
      values: state.history.map((s) => s.temps[id]),
    });
  }
  for (const fan of state.config.fans) {
    const key = String(fan.index);
    if (!state.history.some((s) => s.duty[key] !== undefined)) continue;
    series.push({
      key: `duty${key}`, label: `${fan.name} duty`, kind: 'duty',
      color: chartPalette()[color++ % chartPalette().length],
      values: state.history.map((s) => s.duty[key]),
    });
  }
  return series;
}

/** Full redraw: the canvas and the legend. Called when the data or the
 *  series change. Hover and drag only repaint the canvas, via paintChart,
 *  because rebuilding the legend sixty times a second would both waste work
 *  and swallow clicks on it mid-hover. */
function drawChart() {
  if (!state.config) return;               // resized before the first answer
  paintChart();
  renderLegend(seriesForChart());
}

function schedulePaint() {
  if (state.paintQueued) return;
  state.paintQueued = true;
  requestAnimationFrame(() => { state.paintQueued = false; paintChart(); });
}

function fmtChartTime(epoch, span, withSeconds) {
  const date = new Date(epoch * 1000);
  const options = { hour: '2-digit', minute: '2-digit' };
  if (withSeconds) options.second = '2-digit';
  const time = date.toLocaleTimeString([], options);
  if (span > 20 * 3600 || date.toDateString() !== new Date().toDateString()) {
    return `${date.toLocaleDateString([], { weekday: 'short' })} ${time}`;
  }
  return time;
}

/** Index of the sample nearest `t`, by binary search on the sorted times. */
function nearestSample(times, t) {
  let lo = 0;
  let hi = times.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (times[mid] < t) lo = mid; else hi = mid;
  }
  return Math.abs(times[lo] - t) <= Math.abs(times[hi] - t) ? lo : hi;
}

function paintChart() {
  const canvas = document.getElementById('chart');
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  // Reallocating the backing store is far costlier than drawing, and hover
  // repaints every frame, so only resize when the element actually did.
  const backingW = Math.round(width * dpr), backingH = Math.round(height * dpr);
  if (canvas.width !== backingW || canvas.height !== backingH) {
    canvas.width = backingW;
    canvas.height = backingH;
  }

  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const pad = { l: 34, r: 12, t: 10, b: 20 };
  const plotW = width - pad.l - pad.r;
  const plotH = height - pad.t - pad.b;

  const styles = getComputedStyle(document.documentElement);
  const lineColor = styles.getPropertyValue('--line').trim() || '#2a323e';
  const mutedColor = styles.getPropertyValue('--muted').trim() || '#8b98a9';
  const panelColor = styles.getPropertyValue('--panel').trim() || '#161b23';
  const accent = styles.getPropertyValue('--accent').trim() || '#4aa3ff';

  ctx.strokeStyle = lineColor;
  ctx.fillStyle = mutedColor;
  ctx.font = '10px ui-monospace, monospace';
  ctx.lineWidth = 1;
  for (let value = 0; value <= 100; value += 25) {
    const y = pad.t + plotH - (value / 100) * plotH;
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(width - pad.r, y);
    ctx.stroke();
    ctx.textAlign = 'right';
    ctx.fillText(String(value), pad.l - 6, y + 3);
  }

  const history = state.history;
  if (history.length < 2) {
    ctx.textAlign = 'center';
    ctx.fillText(state.zoom ? 'no samples in this window' : 'collecting data…', width / 2, height / 2);
    state.chartGeom = null;
    hideChartTip();
    return;
  }

  const times = history.map((s) => s.t);
  // Zoomed, the window is exactly what was selected, even where it runs past
  // the first or last sample; otherwise it spans the data.
  const tMin = state.zoom ? state.zoom.from : times[0];
  const tMax = state.zoom ? state.zoom.to : times[times.length - 1];
  const span = Math.max(tMax - tMin, 1);
  const xAt = (t) => pad.l + ((t - tMin) / span) * plotW;
  const yAt = (v) => pad.t + plotH - (clamp(v, 0, 100) / 100) * plotH;
  state.chartGeom = { pad, plotW, plotH, tMin, tMax, span };

  const withSeconds = span < 900;
  ctx.fillStyle = mutedColor;
  for (let i = 0; i <= 4; i++) {
    const t = tMin + (span * i) / 4;
    ctx.textAlign = i === 0 ? 'left' : i === 4 ? 'right' : 'center';
    ctx.fillText(fmtChartTime(t, span, withSeconds), xAt(t), height - 6);
  }

  const series = seriesForChart().filter((item) => !state.hidden.has(item.key));
  ctx.save();
  ctx.beginPath();
  ctx.rect(pad.l, pad.t - 2, plotW, plotH + 4);
  ctx.clip();
  ctx.lineWidth = 1.6;
  ctx.lineJoin = 'round';
  for (const item of series) {
    ctx.strokeStyle = item.color;
    ctx.setLineDash(item.kind === 'duty' ? [4, 3] : []);
    ctx.beginPath();
    let started = false;
    item.values.forEach((value, i) => {
      if (value === undefined || value === null) { started = false; return; }
      const x = xAt(times[i]), y = yAt(value);
      if (started) ctx.lineTo(x, y); else { ctx.moveTo(x, y); started = true; }
    });
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.restore();

  // The window being dragged out for zooming.
  if (state.drag) {
    const a = clamp(Math.min(state.drag.startX, state.drag.x), pad.l, pad.l + plotW);
    const b = clamp(Math.max(state.drag.startX, state.drag.x), pad.l, pad.l + plotW);
    ctx.fillStyle = hexToRgba(accent, 0.14);
    ctx.fillRect(a, pad.t, b - a, plotH);
    ctx.strokeStyle = hexToRgba(accent, 0.8);
    ctx.lineWidth = 1;
    ctx.strokeRect(Math.round(a) + 0.5, pad.t + 0.5, Math.round(b - a), plotH - 1);
    hideChartTip();
    return;
  }

  // Hover: a crosshair on the nearest sample, a dot on every visible line,
  // and a readout of each value at that moment. The line closest to the
  // cursor is emphasised, so pointing at one trace reads out that trace.
  if (!state.hover) { hideChartTip(); return; }
  const cursorT = tMin + ((clamp(state.hover.x, pad.l, pad.l + plotW) - pad.l) / plotW) * span;
  const index = nearestSample(times, cursorT);
  const sampleT = times[index];
  if (sampleT < tMin || sampleT > tMax) { hideChartTip(); return; }
  const x = Math.round(xAt(sampleT)) + 0.5;

  const entries = [];
  for (const item of series) {
    const value = item.values[index];
    if (value === undefined || value === null) continue;
    entries.push({ key: item.key, label: item.label, kind: item.kind,
                   color: item.color, value, y: yAt(value) });
  }
  let nearest = null;
  for (const entry of entries) {
    if (!nearest || Math.abs(entry.y - state.hover.y) < Math.abs(nearest.y - state.hover.y)) {
      nearest = entry;
    }
  }

  ctx.save();
  ctx.strokeStyle = mutedColor;
  ctx.globalAlpha = 0.7;
  ctx.setLineDash([3, 3]);
  ctx.beginPath();
  ctx.moveTo(x, pad.t);
  ctx.lineTo(x, pad.t + plotH);
  ctx.stroke();
  ctx.restore();
  for (const entry of entries) {
    const emphasised = nearest && entry.key === nearest.key;
    ctx.beginPath();
    ctx.arc(x, entry.y, emphasised ? 5 : 3, 0, Math.PI * 2);
    ctx.fillStyle = entry.color;
    ctx.fill();
    ctx.lineWidth = emphasised ? 2 : 1.5;
    ctx.strokeStyle = panelColor;
    ctx.stroke();
  }
  showChartTip(x, sampleT, span, entries, nearest ? nearest.key : null);
}

function hexToRgba(colour, alpha) {
  const match = /^#?([0-9a-f]{6})$/i.exec((colour || '').trim());
  if (!match) return `rgba(74,163,255,${alpha})`;
  const value = parseInt(match[1], 16);
  return `rgba(${(value >> 16) & 255},${(value >> 8) & 255},${value & 255},${alpha})`;
}

function showChartTip(x, time, span, entries, nearestKey) {
  const tip = document.getElementById('chart-tip');
  const wrap = document.getElementById('chart-wrap');
  if (!entries.length) { hideChartTip(); return; }
  const rows = entries.slice().sort((a, b) => b.value - a.value).map((entry) => {
    const value = entry.kind === 'duty' ? `${Math.round(entry.value)}%` : `${entry.value.toFixed(1)}°C`;
    return el('div', { class: `tip-row${entry.key === nearestKey ? ' near' : ''}` },
      el('i', { style: `background:${entry.color}` }),
      el('span', { class: 'tip-label', text: entry.label }),
      el('b', { text: value }));
  });
  tip.replaceChildren(
    el('div', { class: 'tip-time', text: fmtChartTime(time, span, true) }), ...rows);
  tip.hidden = false;
  const geom = state.chartGeom;
  const tipW = tip.offsetWidth;
  const left = x + 14 + tipW > wrap.clientWidth ? x - 14 - tipW : x + 14;
  tip.style.left = `${Math.max(0, left)}px`;
  tip.style.top = `${geom ? geom.pad.t : 0}px`;
}

function hideChartTip() {
  const tip = document.getElementById('chart-tip');
  if (tip && !tip.hidden) tip.hidden = true;
}

/* -- zoom -- */

function chartPoint(event) {
  const rect = document.getElementById('chart').getBoundingClientRect();
  return { x: event.clientX - rect.left, y: event.clientY - rect.top };
}

function inPlot(point) {
  const g = state.chartGeom;
  return Boolean(g) && point.x >= g.pad.l && point.x <= g.pad.l + g.plotW
    && point.y >= g.pad.t && point.y <= g.pad.t + g.plotH;
}

function timeAtX(x) {
  const g = state.chartGeom;
  return g.tMin + ((clamp(x, g.pad.l, g.pad.l + g.plotW) - g.pad.l) / g.plotW) * g.span;
}

function zoomTo(from, to) {
  // Below about twenty seconds there are only a handful of samples to show.
  if (to - from < 20) {
    const middle = (from + to) / 2;
    from = middle - 10;
    to = middle + 10;
  }
  state.zoomStack.push(state.zoom);
  state.zoom = { from, to };
  loadZoomed();
}

/** Fetch just the zoomed window from the daemon, so the decimation budget is
 *  spent there and zooming reveals real detail rather than stretched pixels. */
async function loadZoomed() {
  const { from, to } = state.zoom;
  syncZoomUi();
  try {
    const data = await api(`/api/history?since=${from.toFixed(1)}&until=${to.toFixed(1)}&points=600`);
    if (!state.zoom || state.zoom.from !== from) return;   // zoomed again meanwhile
    state.history = data.samples;
  } catch (err) {
    toast(err.message, true);
  }
  drawChart();
}

function zoomOut() {
  if (!state.zoom) return;
  state.zoom = state.zoomStack.pop() || null;
  if (state.zoom) loadZoomed();
  else { syncZoomUi(); pollHistory(); }
}

function resetZoom() {
  if (!state.zoom) return;
  state.zoom = null;
  state.zoomStack = [];
  syncZoomUi();
  pollHistory();
}

function syncZoomUi() {
  const zoomed = Boolean(state.zoom);
  document.getElementById('btn-zoom-out').hidden = !zoomed;
  document.getElementById('btn-zoom-reset').hidden = !zoomed || state.zoomStack.length < 2;
  const tag = document.getElementById('zoom-tag');
  tag.hidden = !zoomed;
  if (zoomed) {
    const span = state.zoom.to - state.zoom.from;
    const withSeconds = span < 900;
    tag.textContent = `${fmtChartTime(state.zoom.from, span, withSeconds)} – `
      + `${fmtChartTime(state.zoom.to, span, withSeconds)}`;
  }
  document.getElementById('chart-range').disabled = zoomed;
}

function bindChart() {
  const canvas = document.getElementById('chart');
  canvas.addEventListener('pointermove', (event) => {
    const point = chartPoint(event);
    if (state.drag) { state.drag.x = point.x; schedulePaint(); return; }
    state.hover = inPlot(point) ? point : null;
    schedulePaint();
  });
  canvas.addEventListener('pointerleave', () => {
    if (state.drag) return;
    state.hover = null;
    schedulePaint();
  });
  canvas.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    const point = chartPoint(event);
    if (!inPlot(point)) return;
    state.drag = { startX: point.x, x: point.x };
    try { canvas.setPointerCapture(event.pointerId); } catch (_) { /* optional */ }
    schedulePaint();
  });
  const finish = (event) => {
    if (!state.drag) return;
    const { startX, x } = state.drag;
    state.drag = null;
    try { canvas.releasePointerCapture(event.pointerId); } catch (_) { /* already gone */ }
    // A drag of a few pixels is a click, not a selection.
    if (Math.abs(x - startX) >= 8 && state.chartGeom) {
      const a = timeAtX(startX), b = timeAtX(x);
      zoomTo(Math.min(a, b), Math.max(a, b));
    } else {
      schedulePaint();
    }
  };
  canvas.addEventListener('pointerup', finish);
  canvas.addEventListener('pointercancel', () => { state.drag = null; schedulePaint(); });
  canvas.addEventListener('dblclick', (event) => { event.preventDefault(); resetZoom(); });
  document.getElementById('btn-zoom-out').onclick = zoomOut;
  document.getElementById('btn-zoom-reset').onclick = resetZoom;
  window.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && state.zoom && !document.querySelector('dialog[open]')) resetZoom();
  });
}

/* Each legend entry is a toggle: click hides or shows that series, shift-click
 * shows it on its own. Hidden entries stay in the legend, dimmed, so they can
 * be switched back on. */
function renderLegend(series) {
  const keys = series.map((item) => item.key);
  // Forget entries for series that no longer exist (a sensor was unassigned).
  for (const key of [...state.hidden]) if (!keys.includes(key)) state.hidden.delete(key);

  const items = series.map((item) => {
    const visible = !state.hidden.has(item.key);
    const button = el('button', {
      type: 'button', class: 'legend-item',
      title: visible ? 'Click to hide · shift-click to show only this'
                     : 'Click to show · shift-click to show only this',
      onclick: (event) => {
        if (event.shiftKey) {
          soloSeries(item.key, keys);
        } else if (visible && state.hidden.size === keys.length - 1) {
          // Hiding the last visible series would leave an empty chart; treat
          // it as "show everything" instead, which is what people expect.
          state.hidden.clear();
        } else {
          state.hidden[visible ? 'add' : 'delete'](item.key);
        }
        saveHidden();
        drawChart();
      },
    }, el('i', { style: `background:${item.color}` }), document.createTextNode(item.label));
    button.setAttribute('aria-pressed', String(visible));
    return button;
  });

  const anyHidden = state.hidden.size > 0;
  document.getElementById('legend').replaceChildren(...items);
  const showAll = document.getElementById('btn-legend-all');
  showAll.hidden = !anyHidden;
  document.getElementById('legend-help').hidden = series.length < 2;
}

function soloSeries(key, keys) {
  const alreadySolo = !state.hidden.has(key) && state.hidden.size === keys.length - 1;
  state.hidden = alreadySolo ? new Set() : new Set(keys.filter((k) => k !== key));
}

/* ----------------------------------------------------------------- wiring */

function openSettings() {
  const control = state.config.control;
  document.getElementById('set-failsafe').value = control.failsafe_duty;
  document.getElementById('set-stall').value = control.stall_seconds;
  document.getElementById('set-history').value = state.config.history.days;
  document.getElementById('set-email').checked = state.config.alarms.email;
  document.getElementById('btn-lock').hidden = !state.snapshot.auth.unlocked;
  renderLimits();
  document.getElementById('listen-info').textContent =
    `${state.config.http.bind}:${state.config.http.port}`;
  renderAppearance();
  document.getElementById('settings').showModal();
}

/** One row for each kind of device that this server has. */
function renderLimits() {
  const rows = Object.entries(state.snapshot.limits).filter(([, limit]) => limit.count);
  document.getElementById('limit-rows').replaceChildren(...rows.map(([kind, limit]) => {
    const chosen = state.config.limits[kind];
    const field = (key, title) => {
      const input = el('input', {
        type: 'number', id: `limit-${kind}-${key}`, min: '35', step: '1',
        max: limit.reported === null ? '120' : String(limit.reported),
        placeholder: String(limit[key]),
        value: chosen[key] === null ? '' : String(chosen[key]),
        oninput: () => {
          chosen[key] = input.value === '' ? null : Number(input.value);
          markDirty();
        },
      });
      return el('div', { class: 'field' },
        el('label', { for: `limit-${kind}-${key}`, text: title }), input);
    };
    return el('div', { class: 'row limit-row' },
      el('div', { class: 'field', text: limit.name }),
      field('warn', 'Message from (°C)'), field('full', 'Full speed from (°C)'));
  }));
}

function renderAppearance() {
  const ui = state.config.ui;

  document.querySelectorAll('#theme-seg button').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.themeValue === ui.theme));
  });

  const swatch = (colour, title) => {
    const button = el('button', {
      class: 'swatch', type: 'button', title,
      style: `background:${colour}`,
      onclick: () => selectAccent(colour),
    });
    button.setAttribute('aria-pressed', String(colour === ui.accent));
    return button;
  };

  document.getElementById('accent-presets').replaceChildren(
    ...ACCENT_PRESETS.map(([colour, name]) => swatch(colour, name)));

  const favorites = document.getElementById('accent-favorites');
  if (!ui.favorites.length) {
    favorites.replaceChildren(el('span', {
      class: 'favorites-empty',
      text: 'No favourites yet — pick a colour and press “Save to favourites”.',
    }));
  } else {
    favorites.replaceChildren(...ui.favorites.map((colour) => {
      const button = swatch(colour, colour);
      button.append(el('button', {
        class: 'remove', type: 'button', title: `Remove ${colour}`, text: '×',
        onclick: (event) => { event.stopPropagation(); removeFavorite(colour); },
      }));
      return button;
    }));
  }
  document.getElementById('fav-count').textContent =
    `${ui.favorites.length}/${MAX_FAVORITES}`;

  document.getElementById('accent-picker').value = ui.accent;
  document.getElementById('accent-hex').value = ui.accent;
  document.getElementById('btn-fav-add').disabled =
    ui.favorites.includes(ui.accent) || ui.favorites.length >= MAX_FAVORITES;
}

function selectAccent(colour) {
  if (!hexOk(colour)) return;
  state.config.ui.accent = colour.toLowerCase();
  applyAccent(state.config.ui.accent);   // instant, no Apply needed
  renderAppearance();
  saveUi({ accent: state.config.ui.accent });
}

function addFavorite() {
  const ui = state.config.ui;
  if (ui.favorites.includes(ui.accent)) return;
  if (ui.favorites.length >= MAX_FAVORITES) {
    toast(`Favourites are full (${MAX_FAVORITES}) — remove one first`, true);
    return;
  }
  const favorites = [ui.accent, ...ui.favorites].slice(0, MAX_FAVORITES);
  renderAppearanceAfter(saveUi({ favorites }), favorites);
}

function removeFavorite(colour) {
  const favorites = state.config.ui.favorites.filter((c) => c !== colour);
  renderAppearanceAfter(saveUi({ favorites }), favorites);
}

function renderAppearanceAfter(promise, favorites) {
  state.config.ui.favorites = favorites;
  renderAppearance();
  return promise;
}

function bindAppearance() {
  document.getElementById('theme-seg').addEventListener('click', (event) => {
    const value = event.target.dataset ? event.target.dataset.themeValue : null;
    if (!value) return;
    state.config.ui.theme = value;
    applyTheme(value);
    renderAppearance();
    saveUi({ theme: value });
  });

  // Follow the OS while the preference is "system".
  window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
    if (state.config && state.config.ui.theme === 'system') applyTheme('system');
  });

  const picker = document.getElementById('accent-picker');
  const hex = document.getElementById('accent-hex');

  // Live preview while dragging round the wheel; only persist on commit.
  picker.addEventListener('input', () => {
    state.config.ui.accent = picker.value.toLowerCase();
    hex.value = state.config.ui.accent;
    applyAccent(state.config.ui.accent);
  });
  picker.addEventListener('change', () => selectAccent(picker.value));

  hex.addEventListener('change', () => {
    const value = hex.value.trim().toLowerCase();
    if (hexOk(value)) {
      selectAccent(value);
    } else {
      toast('Enter a colour as #rrggbb', true);
      hex.value = state.config.ui.accent;
    }
  });

  document.getElementById('btn-fav-add').onclick = addFavorite;
}

/* ---------------------------------------------------------- sensors dialog */

const SOURCE_GROUPS = [
  ['device', 'Commander Pro probes'],
  ['storage', 'Storage controller'],
  ['host', 'Host sensors'],
];

/** Which sensors a fan is using, mapped to the fan names using them. */
function sensorsInUse() {
  const used = new Map();
  for (const fan of state.config.fans) {
    for (const id of fan.sensors) {
      if (!used.has(id)) used.set(id, []);
      used.get(id).push(fan.name);
    }
  }
  return used;
}

function renderSensorsDialog() {
  const container = document.getElementById('sensor-rows');
  const catalog = (state.snapshot && state.snapshot.sensors) || [];
  const temps = (state.snapshot && state.snapshot.temps) || {};
  const names = state.config.sensor_names || {};
  const charted = new Set(state.config.ui.chart_sensors || []);
  const used = sensorsInUse();

  state.sensorReadingCells = new Map();

  if (!catalog.length) {
    container.replaceChildren(el('p', { class: 'hint-text', text: 'No sensors detected yet.' }));
    return;
  }

  const groups = [];
  for (const [source, title] of SOURCE_GROUPS) {
    const entries = catalog.filter((c) => c.source === source);
    if (!entries.length) continue;

    const group = el('div', { class: 'sensor-group' }, el('h3', { text: title }));
    for (const sensor of entries) {
      const usedBy = used.get(sensor.id);
      const fallback = sensor.default_label || sensor.label;

      const input = el('input', {
        type: 'text', maxlength: '40', placeholder: fallback,
        value: names[sensor.id] || '',
      });
      input.addEventListener('change', () => renameSensor(sensor.id, input.value));

      const box = el('input', { type: 'checkbox' });
      box.checked = charted.has(sensor.id) || Boolean(usedBy);
      // A sensor a fan reads is always graphed; the box shows that rather than
      // offering a choice that would be overridden anyway.
      box.disabled = Boolean(usedBy);
      box.addEventListener('change', () => toggleChartSensor(sensor.id, box.checked));

      const label = el('label', {
        text: usedBy ? `in use: ${usedBy.join(', ')}` : 'graph',
      });
      label.addEventListener('click', () => { if (!box.disabled) box.click(); });

      const value = temps[sensor.id];
      const nameCell = el('div', { class: 'name' }, input);
      if (names[sensor.id]) {
        nameCell.append(el('div', { class: 'default-hint', text: fallback }));
      }

      const reading = el('span', {
        class: 'reading',
        text: value === undefined ? '—' : `${value.toFixed(1)}°`,
      });
      state.sensorReadingCells.set(sensor.id, reading);

      group.append(el('div', { class: 'sensor-row' },
        nameCell, reading, el('div', { class: 'graph' }, box, label),
      ));
    }
    groups.push(group);
  }
  container.replaceChildren(...groups);
}

/** Poll refresh for the open dialog: values only, never the inputs. */
function updateSensorDialogReadings() {
  const temps = (state.snapshot && state.snapshot.temps) || {};
  for (const [id, cell] of state.sensorReadingCells || []) {
    const value = temps[id];
    cell.textContent = value === undefined ? '—' : `${value.toFixed(1)}°`;
  }
}

async function renameSensor(id, raw) {
  const name = raw.trim().slice(0, 40);
  const names = Object.assign({}, state.config.sensor_names);
  if (name) names[id] = name; else delete names[id];
  state.config.sensor_names = names;
  // A partial PUT: the server merges, so this cannot disturb fan settings.
  try {
    await savePart({ sensor_names: names });
  } catch (err) {
    toast(err.message, true);
    return;
  }
  renderSensorsDialog();
}

async function toggleChartSensor(id, on) {
  const current = new Set(state.config.ui.chart_sensors || []);
  if (on) current.add(id); else current.delete(id);
  const chart_sensors = [...current];
  state.config.ui.chart_sensors = chart_sensors;
  await saveUi({ chart_sensors });
  drawChart();
}

function bindSensorsDialog() {
  document.getElementById('btn-sensors').onclick = () => {
    renderSensorsDialog();
    document.getElementById('sensors-dialog').showModal();
  };
  document.getElementById('sensors-close').onclick = () =>
    document.getElementById('sensors-dialog').close();
  document.getElementById('sensors-reset').onclick = async () => {
    // Replacing the whole map is what clears it: a merge of {} would be a no-op.
    state.config.sensor_names = {};
    try {
      await savePart({ sensor_names: {} });
      toast('Sensor names reset');
    } catch (err) {
      toast(err.message, true);
    }
    renderSensorsDialog();
  };
}

function bindSettings() {
  const bind = (id, apply) => {
    document.getElementById(id).addEventListener('input', (event) => {
      apply(event.target);
      markDirty();
    });
  };
  bind('set-failsafe', (t) => { state.config.control.failsafe_duty = Number(t.value); });
  bind('set-stall', (t) => { state.config.control.stall_seconds = Number(t.value); });
  bind('set-history', (t) => { state.config.history.days = Number(t.value); });
  bind('set-email', (t) => { state.config.alarms.email = t.checked; });

  document.getElementById('settings-close').onclick = () =>
    document.getElementById('settings').close();
  document.getElementById('btn-settings').onclick = openSettings;
  document.getElementById('btn-mail-test').onclick = async () => {
    try {
      await api('/api/alarms/test', { method: 'POST' });
      toast('The test message is on its way');
    } catch (err) { toast(err.message, true); }
  };
  document.getElementById('btn-lock').onclick = async () => {
    try {
      await api('/api/lock', { method: 'POST' });
      document.getElementById('btn-lock').hidden = true;
      toast('Locked. The next change needs the key.');
    } catch (err) { toast(err.message, true); }
  };
}

/** Show settings that came from the server, and forget local changes. */
function adoptConfig(config, revision) {
  state.config = deepCopy(config);
  delete state.config.revision;
  state.revision = revision;
  clearDirty();
  for (let i = 1; i <= FAN_COUNT; i++) { syncCard(i); renderSensorList(i); }
}

async function applyChanges() {
  try {
    const saved = await api('/api/config', {
      method: 'PUT',
      body: JSON.stringify(Object.assign({}, state.config, { revision: state.revision })),
    });
    adoptConfig(saved, saved.revision);
    toast('Saved');
  } catch (err) {
    if (err.status === 409) document.getElementById('conflict-dialog').showModal();
    else toast(err.message, true);
  }
}

function bindConflict() {
  const dialog = document.getElementById('conflict-dialog');
  document.getElementById('conflict-cancel').onclick = () => dialog.close();
  const choose = (keepMine) => async () => {
    dialog.close();
    try {
      const present = await api('/api/config');
      if (keepMine) {
        state.revision = present.revision;
        await applyChanges();
      } else {
        adoptConfig(present, present.revision);
        applyTheme(state.config.ui.theme);
        toast('The new settings are shown');
      }
    } catch (err) { toast(err.message, true); }
  };
  document.getElementById('conflict-mine').onclick = choose(true);
  document.getElementById('conflict-theirs').onclick = choose(false);
}

function revertChanges() {
  if (!state.snapshot) return;
  adoptConfig(state.snapshot.config, state.snapshot.revision);
  toast('Reverted');
}

async function poll() {
  try {
    const snapshot = await api('/api/state');
    state.snapshot = snapshot;

    if (!state.config) {
      state.config = deepCopy(snapshot.config);
      state.revision = snapshot.revision;
      applyTheme(state.config.ui.theme);
      const container = document.getElementById('fans');
      for (let i = 1; i <= FAN_COUNT; i++) container.append(buildFanCard(i));
      for (let i = 1; i <= FAN_COUNT; i++) { syncCard(i); }
    } else if (!state.dirty) {
      // Adopt changes made elsewhere (another browser, a config file edit).
      state.revision = snapshot.revision;
      const incoming = JSON.stringify(snapshot.config);
      if (incoming !== JSON.stringify(state.config)) {
        const before = JSON.stringify(state.config.ui);
        state.config = deepCopy(snapshot.config);
        for (let i = 1; i <= FAN_COUNT; i++) syncCard(i);
        if (JSON.stringify(state.config.ui) !== before) {
          applyTheme(state.config.ui.theme);   // changed in another browser
          renderAppearance();
        }
      }
    }

    const catalogKey = snapshot.sensors.map((s) => s.id).join('|');
    if (catalogKey !== state.catalogKey) {
      state.catalogKey = catalogKey;
      for (let i = 1; i <= FAN_COUNT; i++) renderSensorList(i);
    }

    updateLive(snapshot);
    updateStorage(snapshot.storage);
    if (document.getElementById('sensors-dialog').open) updateSensorDialogReadings();
  } catch (err) {
    const banner = document.getElementById('banner');
    banner.hidden = false;
    banner.textContent = err.status ? err.message : 'The server cannot be reached.';
  }
}

async function pollHistory() {
  // A zoomed window is a fixed stretch of the past; refreshing it to "the
  // last N minutes" would yank the view away mid-inspection.
  if (!state.config || state.zoom) return;
  try {
    const seconds = Number(document.getElementById('chart-range').value);
    const since = Date.now() / 1000 - seconds;
    const data = await api(`/api/history?since=${since.toFixed(0)}&points=500`);
    state.history = data.samples;
    drawChart();
  } catch (_) { /* the state poll already surfaces connection errors */ }
}

function main() {
  forgetOldToken();
  bindSettings();
  bindConflict();
  bindAppearance();
  bindSensorsDialog();
  document.getElementById('btn-apply').onclick = applyChanges;
  document.getElementById('btn-revert').onclick = revertChanges;
  document.getElementById('chart-range').onchange = pollHistory;
  bindChart();
  loadHidden();
  document.getElementById('btn-legend-all').onclick = () => {
    state.hidden.clear();
    saveHidden();
    drawChart();
  };
  window.addEventListener('resize', () => { hideChartTip(); drawChart(); });
  window.addEventListener('beforeunload', (event) => {
    if (state.dirty) { event.preventDefault(); event.returnValue = ''; }
  });

  poll().then(pollHistory);
  setInterval(poll, POLL_MS);
  setInterval(pollHistory, CHART_MS);
}

main();
