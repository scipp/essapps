// The network of the batches in the header: a pill per batch in the column of
// its workflow (`State.network.columns`), the placeholders of the batches not
// made yet, and an arrow from each batch to each batch that reads it. The rows
// that the chain of the batch shown takes come first, so that the header,
// collapsed, clips the drawing to them. `layout` places the nodes and knows no
// DOM; `drawNetwork` and `markNetwork` draw them.

import {h} from './dom.js';

const COLUMN = 214; // px from one column to the next
const NODE = {width: 182, height: 38};
const ROW = 54; // px from one row to the next
const TOP = 5; // px above the first row
const LABELS = 32; // px below the last row, for the titles of the columns

// The key of the placeholder "+ Export" after the batch shown.
export const EXPORT = '+export';

// The batch of `placed`, batches placed under one batch, that was shown
// latest, as `recent` lists the labels of the batches shown; the first if
// none of them was shown.
function latest(placed, recent) {
  const rank = (batch) => {
    const at = recent.indexOf(batch.label);
    return at < 0 ? Infinity : at;
  };
  return placed.reduce((best, batch) => (rank(batch) < rank(best) ? batch : best));
}

// The labels of the chain of `shown`, in order: the batches it reads, directly
// or through others, each after the batches of the chain that it reads; then
// `shown`; then, downstream, the batch placed under the one before that was
// shown latest, until none is. An export batch is no step downstream.
function chainOf(shown, batches, recent) {
  const byLabel = new Map(batches.map((b) => [b.label, b]));
  const reads = (label) => Object.values(byLabel.get(label)?.upstream ?? {}).filter((l) => byLabel.has(l));
  const upstream = new Set();
  for (const todo = reads(shown); todo.length; ) {
    const label = todo.pop();
    if (label === shown || upstream.has(label)) continue;
    upstream.add(label);
    todo.push(...reads(label));
  }
  // A batch is one level after the last level of the batches of the chain
  // that it reads; a read that would close a cycle does not count.
  const level = new Map();
  const levelOf = (label, path = new Set()) => {
    if (!level.has(label)) {
      const before = reads(label).filter((l) => upstream.has(l) && !path.has(l));
      const inner = new Set(path).add(label);
      level.set(label, Math.max(-1, ...before.map((l) => levelOf(l, inner))) + 1);
    }
    return level.get(label);
  };
  const order = batches.map((b) => b.label);
  const chain = [...upstream].sort((a, b) => levelOf(a) - levelOf(b) || order.indexOf(a) - order.indexOf(b));
  chain.push(shown);
  for (let above = shown; ; ) {
    const placed = batches.filter((b) => !b.export && b.placed_under === above && !chain.includes(b.label));
    if (!placed.length) break;
    above = latest(placed, recent).label;
    chain.push(above);
  }
  return chain;
}

// The nodes of the network and their arrows. Arguments:
//   batches: the batches as the list orders them (`State.batches`)
//   columns: the column of each spec (`State.network.columns`)
//   placeholders: as `api/batches/counts` returns them
//   shown: the label of the batch shown; recent: the labels of the batches
//     shown, the latest first
//   exportable: whether "+ Export" follows the batch shown
// Returns
//   nodes: {key, column, row, chain, batch | placeholder}, `column` counting
//     only the columns that hold a node
//   edges: {from, to, chain, dashed} between the keys of two nodes
//   rows: the rows of the chain; columns: the workflows of each column; size
// In each column the batches of the chain come first, in chain order. The
// other batches start below the rows of the chain, by workflow, in list
// order; the placeholders follow. "+ Export" takes the first row of its column.
export function layout({batches, columns, placeholders, shown, recent, exportable}) {
  const placed = batches.filter((b) => b.spec in columns);
  const chain = chainOf(shown, placed, recent);
  const inChain = new Set(chain);
  const exportColumn = Math.max(...Object.values(columns));
  const nodes = [
    ...chain.map((label) => placed.find((b) => b.label === label)),
    ...placed.filter((b) => !inChain.has(b.label)),
  ].map((batch) => ({key: batch.label, column: columns[batch.spec], batch, chain: inChain.has(batch.label)}));
  const first = new Map();
  placed.forEach((b, i) => first.has(b.spec) || first.set(b.spec, i));
  const others = (n) => (n.chain ? -1 : first.get(n.batch.spec));
  nodes.sort((a, b) => others(a) - others(b)); // stable: chain order, then list order
  for (const p of placeholders.filter((p) => p.spec in columns)) {
    nodes.push({key: `+new ${p.spec} ${p.after ?? ''}`, column: columns[p.spec], placeholder: p, chain: false});
  }
  if (exportable) {
    const p = {spec: null, workflow: 'Export', after: shown};
    nodes.push({key: EXPORT, column: exportColumn, placeholder: p, chain: false});
  }

  const byColumn = Object.entries(Object.groupBy(nodes, (n) => n.column)).sort(([a], [b]) => a - b);
  const chainRows = Math.max(1, ...byColumn.map(([, here]) => here.filter((n) => n.chain).length));
  let rows = chainRows;
  const titles = byColumn.map(([column, here], i) => {
    let next = 0;
    for (const n of here) {
      if (n.key === EXPORT) n.row = 0;
      else if (n.chain) n.row = next++;
      else {
        next = Math.max(next, chainRows);
        n.row = next++;
      }
      n.column = i;
    }
    rows = Math.max(rows, next);
    return Number(column) === exportColumn ? ['Exports'] : [...new Set(here.map((n) => n.batch?.workflow ?? n.placeholder.workflow))];
  });

  const byKey = new Map(nodes.map((n) => [n.key, n]));
  const edges = [];
  for (const n of nodes) {
    const read = n.batch ? Object.values(n.batch.upstream) : [n.placeholder.after];
    for (const from of read.filter((l) => byKey.has(l))) {
      edges.push({from, to: n.key, chain: n.chain && byKey.get(from).chain, dashed: !n.batch});
    }
  }
  return {nodes, edges, rows: chainRows, columns: titles, size: {columns: byColumn.length, rows}};
}

// The position of a node, in px from the top left of the drawing.
const at = (n) => ({x: n.column * COLUMN, y: TOP + n.row * ROW});

// The height of the header that shows the rows of the chain of `net`, and
// of the drawing of all its rows.
export const collapsedHeight = (net) => TOP + (net.rows - 1) * ROW + NODE.height + TOP;
export const expandedHeight = (net) => TOP + net.size.rows * ROW + LABELS;

// The path of an arrow from the node at `a` to the node at `b`: from the right
// of one to the left of the other, or, in one column, from the bottom of one
// to the top of the other.
function path(a, b) {
  if (a.x === b.x) {
    const x = a.x + NODE.width / 2;
    const [y1, y2] = b.y > a.y ? [a.y + NODE.height, b.y - 2] : [a.y, b.y + NODE.height + 2];
    return `M${x},${y1} L${x},${y2}`;
  }
  const [x1, y1, x2, y2] = [a.x + NODE.width, a.y + NODE.height / 2, b.x - 2, b.y + NODE.height / 2];
  return `M${x1},${y1} C${x1 + 24},${y1} ${x2 - 24},${y2} ${x2},${y2}`;
}

const SVG = 'http://www.w3.org/2000/svg';
function s(tag, attributes = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
  el.append(...children);
  return el;
}

const arrowHead = (id) => s('marker', {id, viewBox: '0 0 8 8', refX: 7, refY: 4, markerWidth: 6, markerHeight: 6, orient: 'auto'}, s('path', {d: 'M0,0 L8,4 L0,8 z'}));

// Draws the nodes of `net`, as `layout` returns it, into `box`. A node keeps
// its button from one drawing to the next, so that the keyboard focus and a
// double click stay. `text(node)` returns {title, count, detail, tooltip} of a
// batch; `click(node, event)` and `open(node)` handle a click and a double
// click. Nodes below the rows of the chain have the class `beyond`.
export function drawNetwork(box, net, {text, click, open}) {
  const width = (net.size.columns - 1) * COLUMN + NODE.width;
  const height = expandedHeight(net);
  const drawing = box.firstElementChild ?? box.appendChild(h('div', {class: 'net-drawing'}));
  drawing.style.width = `${width}px`;
  drawing.style.height = `${height}px`;
  const kept = new Map([...drawing.querySelectorAll('.net-node')].map((b) => [b.dataset.key, b]));
  const position = new Map(net.nodes.map((n) => [n.key, at(n)]));
  const beyond = (n) => n.row >= net.rows;

  const arrows = s('svg', {width, height, 'aria-hidden': 'true'}, s('defs', {}, arrowHead('net-arrow'), arrowHead('net-arrow-chain')));
  const byKey = new Map(net.nodes.map((n) => [n.key, n]));
  for (const e of net.edges) {
    const [from, to] = [byKey.get(e.from), byKey.get(e.to)];
    const classes = [e.chain && 'chain', e.dashed && 'dashed', (beyond(from) || beyond(to)) && 'beyond'].filter(Boolean);
    arrows.append(s('path', {d: path(position.get(from.key), position.get(to.key)), class: classes.join(' '), 'marker-end': `url(#net-arrow${e.chain ? '-chain' : ''})`}));
  }

  const buttons = net.nodes.map((n) => {
    const button = kept.get(n.key) ?? h('button', {type: 'button', 'data-key': n.key, onclick: (event) => click(button.node, event), ondblclick: () => open(button.node)});
    kept.delete(n.key);
    button.node = n;
    const {x, y} = position.get(n.key);
    button.style.left = `${x}px`;
    button.style.top = `${y}px`;
    button.className = ['net-node', n.placeholder && 'placeholder', n.chain && 'chain', beyond(n) && 'beyond'].filter(Boolean).join(' ');
    if (n.placeholder) {
      button.removeAttribute('title');
      button.replaceChildren(`+ ${n.placeholder.workflow}`);
    } else {
      const said = text(n);
      button.title = said.tooltip;
      button.replaceChildren(
        h('span', {class: 'net-line'}, h('span', {class: 'net-title', text: said.title}), h('span', {class: 'n', text: said.count}), h('span', {class: 'caret', 'aria-hidden': 'true'})),
        h('span', {class: `net-detail${said.bad ? ' bad' : ''}`, text: said.detail}),
      );
    }
    return button;
  });
  const labels = net.columns.map((titles, i) => h('span', {class: 'net-column beyond', 'aria-hidden': 'true', style: `left: ${i * COLUMN + 4}px; top: ${TOP + net.size.rows * ROW + 6}px`, text: titles.join(' · ')}));
  drawing.replaceChildren(arrows, ...buttons, ...labels);
}

// Marks the nodes in `box` for the batch `shown`, the node `selected` and
// whether the network is `expanded`.
export function markNetwork(box, {shown, selected, expanded}) {
  box.classList.toggle('expanded', expanded);
  for (const button of box.querySelectorAll('.net-node')) {
    const {key} = button.dataset;
    const isShown = key === shown;
    button.classList.toggle('shown', isShown);
    button.setAttribute('aria-pressed', String(expanded && key === selected));
    if (isShown) {
      button.setAttribute('aria-current', 'page');
      button.setAttribute('aria-expanded', String(expanded));
      button.querySelector('.caret').textContent = !expanded ? '▾' : key === selected ? '▴' : '';
    } else {
      button.removeAttribute('aria-current');
      button.removeAttribute('aria-expanded');
    }
  }
}
