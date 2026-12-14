// The network of the batches in the header: a pill per batch in the column of
// its workflow (`State.network.columns`), the placeholders of the batches not
// made yet, and an arrow from each batch to each batch that reads it. The rows
// that the chain of the batch shown takes come first, so that the header,
// collapsed, clips the drawing to them. `layout` places the nodes and knows no
// DOM; `drawNetwork` and `markNetwork` draw them.

import {h, s} from './dom.js';

const COLUMN = 214; // px from one column to the next
const NODE = {width: 182, height: 38};
const ROW = 54; // px from one row to the next
const TOP = 5; // px above the first row
const LABELS = 32; // px below the last row, for the titles of the columns
const DIP = 10; // px below a row, for the control points of an arrow that passes under it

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

// The labels of the chain of `shown`: the batches it reads, directly or
// through others; `shown`; then, downstream, the batch placed under the one
// before that was shown latest, until none is. An export batch is no step
// downstream.
function chainOf(shown, batches, recent) {
  const byLabel = new Map(batches.map((b) => [b.label, b]));
  const reads = (label) => Object.values(byLabel.get(label)?.upstream ?? {});
  const chain = new Set([shown]);
  for (const todo = reads(shown); todo.length; ) {
    const label = todo.pop();
    if (chain.has(label) || !byLabel.has(label)) continue;
    chain.add(label);
    todo.push(...reads(label));
  }
  for (let above = shown; ; ) {
    const placed = batches.filter((b) => !b.export && b.placed_under === above && !chain.has(b.label));
    if (!placed.length) break;
    above = latest(placed, recent).label;
    chain.add(above);
  }
  return chain;
}

// The nodes of the network and their arrows. Arguments:
//   batches: the batches as the list orders them (`State.batches`)
//   columns: the column of each spec (`State.network.columns`)
//   exportColumn: the column of the export specs (`State.network.export_column`)
//   placeholders: as `api/batches/counts` returns them
//   shown: the label of the batch shown; recent: the labels of the batches
//     shown, the latest first
//   exportable: whether "+ Export" comes after the batch shown
// Returns
//   nodes: {key, column, row, chain, batch | placeholder}, `column` counting
//     only the columns that hold a node; in the order of reading, by row,
//     then by column, which is the order of Tab
//   edges: {from, to, chain, dashed, under} between the keys of two nodes;
//     `under` if a node between them in their row would hide a straight arrow,
//     so that the arrow passes under the row
//   rows: the rows of the chain; columns: the workflows of each column; size
// In each column the batches of the chain come first. The other batches start
// below the rows of the chain, by workflow; each group is in list order. The
// placeholders come last. "+ Export" takes the first row of its column.
export function layout({batches, columns, exportColumn, placeholders, shown, recent, exportable}) {
  const placed = batches.filter((b) => b.spec in columns);
  const chain = chainOf(shown, placed, recent);
  const first = new Map();
  placed.forEach((b, i) => first.has(b.spec) || first.set(b.spec, i));
  const group = (b) => (chain.has(b.label) ? -1 : first.get(b.spec));
  const nodes = placed
    .toSorted((a, b) => group(a) - group(b)) // stable: in list order within a group
    .map((batch) => ({key: batch.label, column: columns[batch.spec], batch, chain: chain.has(batch.label)}));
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
  const taken = new Set(nodes.map((n) => `${n.column} ${n.row}`));
  const under = (a, b) => {
    if (a.row !== b.row) return false;
    for (let c = Math.min(a.column, b.column) + 1; c < Math.max(a.column, b.column); c++) {
      if (taken.has(`${c} ${a.row}`)) return true;
    }
    return false;
  };
  const edges = [];
  for (const n of nodes) {
    const read = n.batch ? Object.values(n.batch.upstream) : [n.placeholder.after];
    for (const from of read.filter((l) => byKey.has(l))) {
      const a = byKey.get(from);
      edges.push({from, to: n.key, chain: n.chain && a.chain, dashed: !n.batch, under: under(a, n)});
    }
  }
  nodes.sort((a, b) => a.row - b.row || a.column - b.column);
  return {nodes, edges, rows: chainRows, columns: titles, size: {columns: byColumn.length, rows}};
}

// The position of a node, in px from the top left of the drawing.
const at = (n) => ({x: n.column * COLUMN, y: TOP + n.row * ROW});

// The height of the header that shows the rows of the chain of `net`, and
// of the drawing of all its rows.
export const collapsedHeight = (net) => TOP + (net.rows - 1) * ROW + NODE.height + TOP;
export const expandedHeight = (net) => TOP + net.size.rows * ROW + LABELS;

// The path of an arrow from node `a` to node `b`: in one column, from the
// bottom of one to the top of the other; `under` the row, from the bottom of
// one to the bottom of the other; else from the right of one to the left of
// the other.
function path(a, b, under) {
  const [p, q] = [at(a), at(b)];
  if (a.column === b.column) {
    const x = p.x + NODE.width / 2;
    const [y1, y2] = q.y > p.y ? [p.y + NODE.height, q.y - 2] : [p.y, q.y + NODE.height + 2];
    return `M${x},${y1} L${x},${y2}`;
  }
  if (under) {
    const [x1, x2, y] = [p.x + NODE.width / 2, q.x + NODE.width / 2, p.y + NODE.height];
    return `M${x1},${y} C${x1},${y + DIP} ${x2},${y + DIP} ${x2},${y + 2}`;
  }
  const [x1, y1, x2, y2] = [p.x + NODE.width, p.y + NODE.height / 2, q.x - 2, q.y + NODE.height / 2];
  return `M${x1},${y1} C${x1 + 24},${y1} ${x2 - 24},${y2} ${x2},${y2}`;
}

const arrowHead = (id) => s('marker', {id, viewBox: '0 0 8 8', refX: 7, refY: 4, markerWidth: 6, markerHeight: 6, orient: 'auto'}, s('path', {d: 'M0,0 L8,4 L0,8 z'}));

// Draws the nodes of `net`, as `layout` returns it, into `box`. A node keeps
// its button from one drawing to the next, so that a double click and the
// keyboard focus stay. `text(node)` returns {title, failed, count, detail,
// bad, tooltip} of a node; `click(node, event)` and `open(node)` handle a
// click and a double click. What lies outside the rows of the chain has the
// class `beyond`.
export function drawNetwork(box, net, {text, click, open}) {
  const width = (net.size.columns - 1) * COLUMN + NODE.width;
  const height = expandedHeight(net);
  const drawing = box.firstElementChild ?? box.appendChild(h('div', {class: 'net-drawing'}));
  drawing.style.width = `${width}px`;
  drawing.style.height = `${height}px`;
  const kept = new Map([...drawing.querySelectorAll('.net-node')].map((b) => [b.dataset.key, b]));
  const beyond = (n) => n.row >= net.rows;

  const arrows = s('svg', {width, height, 'aria-hidden': 'true'}, s('defs', {}, arrowHead('net-arrow'), arrowHead('net-arrow-chain')));
  const byKey = new Map(net.nodes.map((n) => [n.key, n]));
  for (const e of net.edges) {
    const [from, to] = [byKey.get(e.from), byKey.get(e.to)];
    const classes = [e.chain && 'chain', e.dashed && 'dashed', (beyond(from) || beyond(to) || e.under) && 'beyond'].filter(Boolean);
    arrows.append(s('path', {d: path(from, to, e.under), class: classes.join(' '), 'marker-end': `url(#net-arrow${e.chain ? '-chain' : ''})`}));
  }

  const buttons = net.nodes.map((n) => {
    const button = kept.get(n.key) ?? h('button', {type: 'button', 'data-key': n.key, onclick: (event) => click(button.node, event), ondblclick: () => open(button.node)});
    button.node = n;
    const {x, y} = at(n);
    button.style.width = `${NODE.width}px`;
    button.style.height = `${NODE.height}px`;
    button.style.left = `${x}px`;
    button.style.top = `${y}px`;
    button.className = ['net-node', n.placeholder && 'placeholder', n.chain && 'chain', beyond(n) && 'beyond'].filter(Boolean).join(' ');
    const said = text(n);
    if (said.tooltip) button.title = said.tooltip;
    else button.removeAttribute('title');
    button.replaceChildren(
      h(
        'span',
        {class: 'net-line'},
        h('span', {class: 'net-title', text: said.title}),
        said.failed && h('span', {class: 'failed', text: said.failed}),
        said.count && h('span', {class: 'n', text: said.count}),
        h('span', {class: 'caret', 'aria-hidden': 'true'}),
      ),
      h('span', {class: `net-detail${said.bad ? ' bad' : ''}`, text: said.detail}),
    );
    return button;
  });
  const labels = net.columns.map((titles, i) => h('span', {class: 'net-column beyond', 'aria-hidden': 'true', style: `left: ${i * COLUMN + 4}px; top: ${TOP + net.size.rows * ROW + 6}px; max-width: ${COLUMN - 8}px`, text: titles.join(' · ')}));
  // Taking the focused button out of the document drops the focus, even if
  // the same call puts the button back.
  const focused = document.activeElement;
  drawing.replaceChildren(arrows, ...buttons, ...labels);
  if (focused !== document.activeElement && drawing.contains(focused)) focused.focus({preventScroll: true});
}

// Marks the nodes in `box` for the batch `shown`, the node `selected`,
// whether the network is `expanded`, and whether a click on the batch shown
// `opens` the network while collapsed.
export function markNetwork(box, {shown, selected, expanded, opens}) {
  box.classList.toggle('expanded', expanded);
  for (const button of box.querySelectorAll('.net-node')) {
    const {key} = button.dataset;
    const isShown = key === shown;
    button.classList.toggle('shown', isShown);
    button.setAttribute('aria-pressed', String(expanded && key === selected));
    const toggles = isShown && (expanded || opens);
    if (toggles) button.setAttribute('aria-expanded', String(expanded));
    else button.removeAttribute('aria-expanded');
    if (isShown) {
      button.setAttribute('aria-current', 'page');
      button.querySelector('.caret').textContent = !toggles ? '' : !expanded ? '▾' : key === selected ? '▴' : '';
    } else button.removeAttribute('aria-current');
  }
}
