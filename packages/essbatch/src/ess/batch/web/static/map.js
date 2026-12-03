// The map of the workflows above the list of batches, as api/map returns it:
// a node per workflow in the column that the server gives it, and an edge
// from the right of a producer to the left of a consumer, for each pair of
// workflows that a giver of a position joins. The nodes are an ordered list in
// column order, and each states in words what it needs and gives, so the edges
// are decoration, hidden from screen readers.
//
// An edge to the next column turns in the gap between the two. Any other edge
// runs in a lane of its own: above the nodes if it goes right, below them if
// it goes back, which closes a cycle.

import {h} from './dom.js';
import {onChoose} from './list.js';

const LANE = 7; // px between two lanes
const TURN = 8; // px from a node to where the outermost lane turns
const SVG = 'http://www.w3.org/2000/svg';

function s(tag, attributes = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
  el.append(...children);
  return el;
}

const fill = (f) => `${f.output}${f.element ? '[]' : ''} → ${f.position}`;

// Each output that may fill a position of the workflow `n`: its giver with
// the position and whether that is optional.
const fillsOf = (n) => n.needs.flatMap((need) => need.positions.flatMap((p) => p.givers.map((g) => ({...g, position: p.position, optional: p.optional}))));

// An edge per pair of workflows that a giver joins, with what it fills, by
// producer and then consumer.
function edgesOf(map) {
  const found = new Map();
  for (const n of map.nodes) {
    for (const f of fillsOf(n).filter((f) => f.spec !== n.name)) {
      const key = `${f.spec}\n${n.name}`;
      if (!found.has(key)) found.set(key, {producer: f.spec, consumer: n.name, fills: []});
      found.get(key).fills.push(f);
    }
  }
  const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  return [...found.values()].sort((a, b) => order(a.producer, b.producer) || order(a.consumer, b.consumer));
}

// Draws `map` into `box`. The nodes are built again only when the map
// changes, so that the keyboard focus stays. `batch` has `href(label)`,
// `open(label)`, which shows a batch as the list does, and `pills(label)`, its
// counts; `create(name)` opens "New batch" for a workflow.
export function drawMap(box, map, {batch, create}) {
  const drawn = JSON.stringify(map);
  if (drawn !== box.drawn) {
    box.drawn = drawn;
    const rows = {};
    const named = Object.fromEntries(map.nodes.map((n) => [n.name, n]));
    const nodes = map.nodes.map((n) => {
      rows[n.column] = (rows[n.column] ?? 0) + 1;
      return node(n, rows[n.column], named, batch, create);
    });
    const graph = h('div', {class: 'map-graph'}, h('ol', {class: 'map-nodes'}, nodes));
    graph.append(s('svg', {'aria-hidden': 'true'}));
    box.replaceChildren(graph);
    new ResizeObserver(() => route(graph, map)).observe(graph);
  }
  for (const span of box.querySelectorAll('[data-pills]')) span.replaceChildren(...batch.pills(span.dataset.pills));
  route(box.firstChild, map);
}

// An unmet need (`WorkflowNode.unmet`) as one line. A workflow that gives it
// links to its node, which the click scrolls to and marks for a moment,
// without a change of the URL: a change of the hash would be a step of the
// history that shows a page again.
function unmetItem(need, named, batch) {
  const link = (b) => h('a', {href: batch.href(b.label), text: b.title, onclick: onChoose(() => batch.open(b.label))});
  const toNode = (g) =>
    h('a', {
      href: `#${nodeId(g)}`,
      text: named[g].title,
      onclick: (event) => {
        event.preventDefault();
        const target = document.getElementById(nodeId(g));
        target.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'smooth'});
        target.classList.remove('flash');
        void target.offsetWidth; // so that a second click marks it again
        target.classList.add('flash');
      },
    });
  const either = (items) => items.map((item, i) => [i > 0 && ' or ', item]);
  const said = (() => {
    if (need.givers.length === 0) return 'no workflow here gives it.';
    if (need.batches.length === 0) return ['needs a batch of ', either(need.givers.map(toNode)), '.'];
    return ['no row of ', either(need.batches.map(link)), ' has a result yet.'];
  })();
  return h('li', {}, h('span', {class: 'map-label', text: need.params.map((p) => p.title).join(', ')}), ': ', said);
}

const nodeId = (name) => `map-node-${name}`;

function node(n, row, named, batch, create) {
  const words = (label, items) => items.length > 0 && h('p', {class: 'hint'}, h('span', {class: 'map-label', text: label}), ' ', items.join(', '));
  const own = fillsOf(n).filter((f) => f.spec === n.name);
  const ownSaid = `Its output may fill its own parameter: ${own.map(fill).join(', ')}`;
  return h(
    'li',
    {class: 'map-node', id: nodeId(n.name), 'data-name': n.name, style: `grid-area: ${row} / ${n.column + 1}`},
    h('h3', {}, n.title, own.length > 0 && h('span', {class: 'map-own', role: 'img', title: ownSaid, 'aria-label': ownSaid, text: '↻'})),
    words('Needs', n.needs.map((p) => p.title)),
    h('ul', {class: 'map-unmet'}, n.unmet.map((need) => unmetItem(need, named, batch))),
    words('Gives', n.gives.map((o) => o.title)),
    words('Rows from', n.sources),
    n.batches.length > 0 &&
      h(
        'ul',
        {class: 'map-batches'},
        n.batches.map((b) =>
          h('li', {}, h('a', {href: batch.href(b.label), text: b.title, onclick: onChoose(() => batch.open(b.label))}), h('span', {class: 'map-pills', 'data-pills': b.label})),
        ),
      ),
    h('button', {type: 'button', class: 'quiet small', text: '+ New batch', onclick: () => create(n.name)}),
  );
}

// Draws the edges between the nodes as laid out now; nothing while hidden.
function route(graph, map) {
  if (!graph.offsetParent) return;
  const column = Object.fromEntries(map.nodes.map((n) => [n.name, n.column]));
  const links = edgesOf(map);
  const lane = (e) => (column[e.consumer] === column[e.producer] + 1 ? null : column[e.consumer] > column[e.producer] ? 'above' : 'below');
  // The shorter an edge, the nearer to the nodes its lane, and the later it
  // turns into it, so that two edges from one node do not cross.
  const span = (e) => Math.abs(column[e.consumer] - column[e.producer]);
  const lanes = {above: [], below: []};
  for (const e of links) if (lane(e)) lanes[lane(e)].push(e);
  for (const side of Object.values(lanes)) side.sort((a, b) => span(a) - span(b));
  graph.style.padding = `${8 + lanes.above.length * LANE}px 8px ${8 + lanes.below.length * LANE}px`;

  const base = graph.getBoundingClientRect();
  const at = {};
  for (const li of graph.querySelectorAll('.map-node')) {
    const box = li.getBoundingClientRect();
    const y = li.querySelector('h3').getBoundingClientRect().top + 9; // the first line of the title
    at[li.dataset.name] = {left: box.left - base.left, right: box.right - base.left, top: box.top - base.top, bottom: box.bottom - base.top, y: y - base.top};
  }
  // The top or the bottom of the nodes in the columns that an edge spans.
  const edge = (e, side, pick) => {
    const [first, last] = [column[e.producer], column[e.consumer]].sort((a, b) => a - b);
    return pick(...map.nodes.filter((n) => n.column >= first && n.column <= last).map((n) => at[n.name][side]));
  };
  const titles = Object.fromEntries(map.nodes.map((n) => [n.name, n.title]));
  const drawn = links.map((e) => {
    const [from, to] = [at[e.producer], at[e.consumer]];
    const where = lane(e);
    let points;
    if (!where) {
      const x = (from.right + to.left) / 2;
      points = [[from.right, from.y], [x, from.y], [x, to.y], [to.left, to.y]];
    } else {
      const k = lanes[where].indexOf(e) + 1;
      const y = where === 'above' ? edge(e, 'top', Math.min) - k * LANE : edge(e, 'bottom', Math.max) + k * LANE;
      const turn = TURN + (lanes[where].length - k) * 3;
      points = [[from.right, from.y], [from.right + turn, from.y], [from.right + turn, y], [to.left - turn, y], [to.left - turn, to.y], [to.left, to.y]];
    }
    const optional = e.fills.every((f) => f.optional); // each position also accepts a value
    const filled = e.fills.every((f) => f.filled);
    const kind = ['map-edge', optional && 'optional', filled && 'filled'].filter(Boolean).join(' ');
    const said = [`${titles[e.producer]} → ${titles[e.consumer]}`, ...e.fills.map(fill)];
    if (optional) said.push('Optional: the parameter also accepts a value.');
    if (filled) said.push('A row source fills it in each row.');
    const d = rounded(points);
    return s('g', {class: kind}, s('title', {}, said.join('\n')), s('path', {d, class: 'hit'}), s('path', {d, 'marker-end': `url(#arrow-${filled ? 'filled' : 'plain'})`}));
  });
  const arrow = (id) => s('marker', {id, class: id, viewBox: '0 0 8 8', refX: 8, refY: 4, markerWidth: 8, markerHeight: 8, markerUnits: 'userSpaceOnUse', orient: 'auto'}, s('path', {d: 'M0,0 L8,4 L0,8 z'}));
  const svg = graph.querySelector('svg');
  svg.setAttribute('width', graph.scrollWidth);
  svg.setAttribute('height', graph.scrollHeight);
  svg.replaceChildren(s('defs', {}, arrow('arrow-plain'), arrow('arrow-filled')), ...drawn);
}

// A path through `points` with rounded corners.
function rounded(points, r = 6) {
  const toward = (from, to) => from + Math.sign(to - from) * Math.min(r, Math.abs(to - from) / 2);
  let d = `M${points[0]}`;
  for (let i = 1; i < points.length - 1; i++) {
    const [a, b, c] = [points[i - 1], points[i], points[i + 1]];
    d += ` L${toward(b[0], a[0])},${toward(b[1], a[1])} Q${b} ${toward(b[0], c[0])},${toward(b[1], c[1])}`;
  }
  return `${d} L${points.at(-1)}`;
}
