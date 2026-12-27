/* The history: temperatures above, fan power below, both on the same time line. */

import { button, chart, chartGroup, COLOURS, degrees, h, isNumber, lineColour, segment } from './neu.js';
import { link, nameOf, state } from './core.js';

const RANGES = [['15m', '15 min'], ['1h', '1 hour'], ['6h', '6 hours'], ['24h', '24 hours'], ['7d', '7 days']];

/** Every line that can be shown. Its colour belongs to it, whatever else is switched on.
 * When the colours begin again the lines are dashed, and shown only on request. */
function linesOf() {
  const ids = [...new Set([...state.config.fans.flatMap((fan) => fan.sensors), ...state.config.ui.chart_sensors])];
  return {
    temps: ids.map((id, i) => ({ key: id, name: nameOf(id), colour: lineColour(i), dash: i % (2 * COLOURS) >= COLOURS, usual: i < COLOURS })),
    duty: state.snapshot.fans.filter((fan) => fan.connected).map((fan) => ({
      key: String(fan.index), name: state.config.fans.find((f) => f.index === fan.index).name, colour: lineColour(fan.index - 1), usual: true })),
  };
}
const on = (line) => state.shown[line.key] ?? line.usual;

export function history() {
  let answer = null, asked = 0, busy = false, failed = '', wanted = '';
  const group = chartGroup();
  const heat = chart({ label: 'Temperatures', group, format: (v) => degrees(v), axis: (v) => `${v}°` });
  const power = chart({ label: 'Fan power', group, low: 0, high: 100, marks: [0, 50, 100], format: (v) => `${Math.round(v)} %`, axis: (v) => String(v) });
  const keysA = h('div', { class: 'chs' }), keysB = h('div', { class: 'chs' }), problem = h('small', { class: 'cb', role: 'status' });
  const whole = button('Show all', () => group.zoom(null), { class: 'whole' });
  const help = h('small', { class: 'help' }, 'Point at a graph to read all values. Drag across it to enlarge a part.');
  const range = segment(RANGES, state.range, (next) => { state.range = next; if (group.span) group.zoom(null); else read(true); }, 'Time');
  const card = (title, keys, c) => h('section', { class: 'pn hg' }, h('div', { class: 'hd' }, h('h3', null, title), keys), h('div', { class: 'hol' }, c.node));
  const node = h('div', { class: 'hist' }, h('div', { class: 'hx' }, h('h2', null, 'History'), range.node, whole, problem, h('span', { class: 'sp' }), help),
    card('Temperatures', keysA, heat), card('Fan power in per cent', keysB, power));

  /** The form of a freely chosen time, turned into that of a range. */
  function columns(samples, from, to) {
    const out = { t: samples.map((x) => x.t), temps: {}, duty: {}, from, to };
    for (const part of ['temps', 'duty']) {
      for (const key of new Set(samples.flatMap((x) => Object.keys(x[part])))) out[part][key] = samples.map((x) => x[part][key] ?? null);
    }
    const steps = out.t.slice(1).map((t, i) => t - out.t[i]).sort((a, b) => a - b);
    out.step = steps[Math.floor(steps.length / 2)] || 1;
    return out;
  }
  async function read(force) {
    const every = { '15m': 5000, '1h': 15000 }[state.range] || 60000, span = group.span;
    if (!force && (busy || span || Date.now() - asked < every)) return;
    const name = wanted = `${state.range} ${span || ''}`;
    asked = Date.now(); busy = true;
    try {
      const next = span ? columns((await link.get(`/api/history?since=${span[0].toFixed(1)}&until=${span[1].toFixed(1)}&points=600`)).samples, ...span)
        : await link.get(`/api/history?range=${state.range}&points=600`);
      if (name !== wanted) return;               // another time was chosen meanwhile
      answer = next; failed = '';
    } catch (error) {
      if (error.status === undefined) throw error;
      if (name === wanted) failed = 'The history could not be read.';
    } finally { busy = false; }
    draw();
  }
  group.onzoom = () => { draw(); read(true); };

  function keys(place, lines) {
    const text = JSON.stringify(lines.map((l) => [l.key, l.name, on(l)]));
    if (place.dataset.text === text) return;
    const at = [...place.children].indexOf(document.activeElement);
    place.dataset.text = text;
    place.replaceChildren(...lines.map((line) => button([h('i', { class: `ky ${line.dash ? 'half' : ''}`, style: { '--c': line.colour } }), line.name], () => {
      state.shown[line.key] = !on(line); draw();
    }, { class: on(line) ? 'cur' : '', 'aria-pressed': on(line) })));
    place.children[at]?.focus();
  }
  function draw() {
    const { temps, duty } = linesOf();
    keys(keysA, temps); keys(keysB, duty);
    whole.hidden = !group.span; problem.textContent = failed;
    if (!answer) return;
    const time = { from: answer.from, to: answer.to, gap: Math.max(10, answer.step * 2.5) };
    const series = (lines, values) => lines.filter(on).map((line) => ({ ...line, points: answer.t.map((t, i) => [t, isNumber(values[line.key]?.[i]) ? values[line.key][i] : null]) }));
    heat.update({ ...time, series: series(temps, answer.temps) });
    power.update({ ...time, series: series(duty, answer.duty) });
  }
  return { node, remove() { heat.remove(); power.remove(); }, update() { draw(); read(false); } };
}
