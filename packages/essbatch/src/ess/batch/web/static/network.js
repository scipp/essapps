// The network of the batches in the header: a pill per batch in the column of
// its workflow (`State.network.columns`), the placeholders of the batches not
// made yet, and a line from each batch to each batch that reads it. The rows
// that the chain of the batch shown takes come first, so that the header,
// collapsed, clips the drawing to them. `layout` places the nodes and `route`
// the lines, and neither knows the DOM; `drawNetwork` and `markNetwork` draw
// them.

import {h, s} from './dom.js';

const COLUMN = 214; // px from one column to the next
const NODE = {width: 182, height: 38};
const ROW = 54; // px from one row to the next
const TOP = 5; // px above the first row
const LABELS = 32; // px below the last row, for the titles of the columns
const GUTTER = COLUMN - NODE.width; // px between two columns, where lines run up and down
const GAP = ROW - NODE.height; // px between two rows, where lines run across
const LANE = 4; // px between two lines side by side
const RADIUS = 8; // px, of the corners of a line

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

// The batches that `batch` reads, as {label, chosen}: `chosen` if it reads the
// batch only to choose rows.
const batchesRead = (batch) => Object.entries(batch?.upstream ?? {}).map(([name, label]) => ({label, chosen: name in batch.chosen_by}));

// The labels of the chain of `shown`: the batches its rows are made from,
// directly or through others; `shown`; then, downstream, the batch placed under the one
// before that was shown latest, until none is. An export batch is no step
// downstream.
function chainOf(shown, batches, recent) {
  const byLabel = new Map(batches.map((b) => [b.label, b]));
  const reads = (label) => batchesRead(byLabel.get(label)).filter((r) => !r.chosen).map((r) => r.label);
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

// The nodes of the network and their lines. Arguments:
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
//   edges: {from, to, chain, dashed, chosen} between the keys of two nodes;
//     `chosen` if `to` reads `from` only to choose rows
//   rows: the rows of the chain; columns: the workflows of each column; size
// In each column the batches of the chain come first. The other batches start
// below the rows of the chain, by workflow; each group is in list order. The
// placeholders come last. "+ Export" takes the first row of its column. The
// other export batches follow by the row of the batch they read, then from
// right to left, so that their lines cross less.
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

  const byKey = new Map(nodes.map((n) => [n.key, n]));
  const read = (n) => byKey.get(Object.values(n.batch.upstream)[0]);
  const byRead = (a, b) => read(a).row - read(b).row || read(b).column - read(a).column;
  const byColumn = Object.entries(Object.groupBy(nodes, (n) => n.column)).sort(([a], [b]) => a - b);
  const chainRows = Math.max(1, ...byColumn.map(([, here]) => here.filter((n) => n.chain).length));
  let rows = chainRows;
  const titles = byColumn.map(([column, here], i) => {
    if (Number(column) === exportColumn) {
      // The columns before have their rows: the export column is the last.
      const reading = here.filter((n) => !n.chain && n.batch && read(n));
      const at = reading.map((n) => here.indexOf(n));
      reading.toSorted(byRead).forEach((n, j) => (here[at[j]] = n));
    }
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

  const edges = [];
  for (const n of nodes) {
    const reads = n.batch ? batchesRead(n.batch) : [{label: n.placeholder.after, chosen: false}];
    for (const {label: from, chosen} of reads.filter((r) => byKey.has(r.label))) {
      edges.push({from, to: n.key, chain: n.chain && byKey.get(from).chain && !chosen, dashed: !n.batch, chosen});
    }
  }
  nodes.sort((a, b) => a.row - b.row || a.column - b.column);
  return {nodes, edges, rows: chainRows, columns: titles, size: {columns: byColumn.length, rows}};
}

// The height of the header that shows the rows of the chain of `net`, and
// the middle of the gap below them, where a line runs that a node in its row
// would hide; and the height of the drawing of all its rows.
export const collapsedHeight = (net) => TOP + net.rows * ROW - GAP / 2 + TOP;
export const expandedHeight = (net) => TOP + net.size.rows * ROW + LABELS;

// Where the nodes of `net` go, in px from the top left of the drawing: `x` of
// a column, `y` of a row. Column 0 moves right by a gutter if a line has to
// run left of it.
function geometry(net) {
  const byKey = new Map(net.nodes.map((n) => [n.key, n]));
  const left = net.edges.some((e) => byKey.get(e.to).column === 0) ? GUTTER : 0;
  return {x: (column) => left + column * COLUMN, y: (row) => TOP + row * ROW};
}

// All orders of `items`.
function* permutations(items) {
  if (items.length <= 1) return yield items;
  for (let i = 0; i < items.length; i++) {
    for (const rest of permutations(items.toSpliced(i, 1))) yield [items[i], ...rest];
  }
}

// The lines of `net` as a rail map draws them, each as the points of its
// corners: it leaves its node on the right and enters the other on the left.
// Between two columns it runs up or down in the gutter; past a column it
// runs along a row that has no node there, or in the gap between two rows.
// The lines of one node to the nodes of one column share that track, and
// split in the gutter before that column. A line that the collapsed header
// shows keeps to it.
//
// In each gutter and on each track the lines of one node share a lane, and
// the lanes are side by side in the order with the fewest crossings: of two
// lanes, an end of one that turns across the other crosses it where the
// other spans it. Every order is tried, up to 6 lanes; more keep the order
// of the edges.
//
// Returns {from, to, points} per edge, and the width of the drawing.
function route(net) {
  const {x, y} = geometry(net);
  const byKey = new Map(net.nodes.map((n) => [n.key, n]));
  const taken = new Set(net.nodes.map((n) => `${n.column} ${n.row}`));
  const mid = (row) => y(row) + NODE.height / 2;
  const gutter = (column) => x(column) + NODE.width + GUTTER / 2; // right of `column`
  const shown = (n) => n.row < net.rows;
  const clip = collapsedHeight(net);

  // The track of the lines from `a` to `bs`, the nodes of one column, past
  // the columns `lo` to `hi`: a row free there, or a gap between two rows.
  // A row is free if no node is in it there, nor beside, other than `a` and
  // `bs`, whose lines would run on top of the track. A line that the
  // collapsed header shows keeps inside it.
  function track(a, bs, lo, hi) {
    const keep = shown(a) && bs.some(shown);
    if (keep) bs = bs.filter(shown);
    const ends = new Set([a, ...bs].map((n) => `${n.column} ${n.row}`));
    const free = (row) => {
      for (let c = lo - 1; c <= hi + 1; c++) {
        const cell = `${c} ${row}`;
        if (taken.has(cell) && !(ends.has(cell) && (c < lo || c > hi))) return false;
      }
      return true;
    };
    const tracks = [];
    for (let row = 0; row < net.size.rows; row++) if (free(row)) tracks.push({key: `row ${row}`, at: mid(row)});
    for (let row = 1; row <= net.size.rows; row++) tracks.push({key: `gap ${row}`, at: y(row) - GAP / 2, gap: true});
    // A turn costs as much as 30 px of line; a gap, narrower than a row,
    // as much as 8 px.
    const turns = (from, to) => (from === to ? 0 : Math.abs(from - to) + 30);
    const cost = (t) =>
      bs.reduce((sum, b) => sum + turns(mid(a.row), t.at) + turns(t.at, mid(b.row)), 0) + (t.gap ? 8 : 0) + (keep && t.at > clip ? Infinity : 0);
    return tracks.reduce((best, t) => (cost(t) < cost(best) ? t : best));
  }

  const lines = net.edges.map((edge) => ({edge, a: byKey.get(edge.from), b: byKey.get(edge.to)}));
  const tracks = new Map();
  for (const [key, here] of Object.entries(Object.groupBy(lines, ({a, b}) => `${a.key} ${b.column}`))) {
    const {a} = here[0];
    const c = here[0].b.column;
    if (c !== a.column + 1) tracks.set(key, track(a, here.map((l) => l.b), ...(a.column < c ? [a.column + 1, c - 1] : [c, a.column])));
  }

  // A segment runs in a channel, a gutter or a track, from `lo` to `hi`; each
  // of its `ends` turns off to -1 (left or up) or +1 (right or down).
  const segments = [];
  const segment = (line, channel, ends) => {
    const s = {channel, owner: line.a.key, lo: Math.min(ends[0][0], ends[1][0]), hi: Math.max(ends[0][0], ends[1][0]), ends};
    segments.push(s);
    return s;
  };
  for (const line of lines) {
    const {a, b} = line;
    const [ya, yb, out, into] = [mid(a.row), mid(b.row), a.column, b.column - 1];
    // A segment of no length still takes a lane: the line goes straight
    // through it, and keeps out of the lanes of others.
    if (out === into) {
      line.across = segment(line, `gutter ${out}`, [[ya, -1], [yb, 1]]);
      continue;
    }
    const t = (line.track = tracks.get(`${a.key} ${b.column}`));
    const ahead = Math.sign(into - out);
    line.down = segment(line, `gutter ${out}`, [[ya, -1], [t.at, ahead]]);
    line.along = segment(line, t.key, [[gutter(out), Math.sign(ya - t.at)], [gutter(into), Math.sign(yb - t.at)]]);
    line.up = segment(line, `gutter ${into}`, [[t.at, -ahead], [yb, 1]]);
  }

  // An end that turns towards a segment meets it where the segment spans it,
  // or where an end of the segment turns the other way at the same place:
  // then the two run on top of each other.
  const meets = (u, at, turn) => (u.lo < at && at < u.hi) || u.ends.some(([y, t]) => y === at && t === -turn);
  const crossings = (p, q) => {
    let n = 0;
    for (const s of p) for (const [at, turn] of s.ends) if (turn > 0) n += q.filter((u) => meets(u, at, turn)).length;
    for (const s of q) for (const [at, turn] of s.ends) if (turn < 0) n += p.filter((u) => meets(u, at, turn)).length;
    return n;
  };
  const offset = new Map();
  for (const [channel, here] of Object.entries(Object.groupBy(segments, (s) => s.channel))) {
    const lanes = Object.values(Object.groupBy(here, (s) => s.owner));
    const n = lanes.length;
    const cross = lanes.map((p) => lanes.map((q) => (p === q ? 0 : crossings(p, q))));
    const cost = (order) => order.reduce((sum, p, i) => sum + order.slice(i + 1).reduce((s, q) => s + cross[p][q], 0), 0);
    let best = [...lanes.keys()];
    if (n <= 6) for (const order of permutations(best)) if (cost(order) < cost(best)) best = order;
    // The lanes keep clear of the pills beside them. In the gap below the
    // chain the outer lanes may leave the collapsed header; the lines that
    // it shows turn up, and so take the upper lanes.
    const room = channel.startsWith('gutter') ? GUTTER - 10 : channel.startsWith('gap') ? GAP - 4 : NODE.height - 8;
    const step = n > 1 ? Math.min(LANE, room / (n - 1)) : 0;
    best.forEach((lane, i) => lanes[lane].forEach((s) => offset.set(s, (i - (n - 1) / 2) * step)));
  }

  const shift = (s) => offset.get(s);
  let width = x(net.size.columns - 1) + NODE.width;
  const routes = lines.map(({edge, a, b, track: t, across, down, along, up}) => {
    const [ya, yb, xa, xb] = [mid(a.row), mid(b.row), x(a.column) + NODE.width, x(b.column)];
    width = Math.max(width, gutter(a.column) + GUTTER / 2);
    if (!t) {
      const at = gutter(a.column) + shift(across);
      return {...edge, points: [[xa, ya], [at, ya], [at, yb], [xb, yb]]};
    }
    const [x1, x2, at] = [gutter(a.column) + shift(down), gutter(b.column - 1) + shift(up), t.at + shift(along)];
    return {...edge, points: [[xa, ya], [x1, ya], [x1, at], [x2, at], [x2, yb], [xb, yb]]};
  });
  return {routes, width};
}

// The SVG path through `points`, without the corners that are none, each
// corner rounded.
function pathOf(points) {
  const kept = points.filter((p, i) => i === 0 || p[0] !== points[i - 1][0] || p[1] !== points[i - 1][1]);
  const turns = kept.filter((p, i) => i === 0 || i === kept.length - 1 || (p[0] - kept[i - 1][0]) * (kept[i + 1][1] - p[1]) !== (p[1] - kept[i - 1][1]) * (kept[i + 1][0] - p[0]));
  let d = `M${turns[0]}`;
  for (let i = 1; i < turns.length - 1; i++) {
    const [a, b, c] = turns.slice(i - 1, i + 2);
    const [l1, l2] = [Math.hypot(b[0] - a[0], b[1] - a[1]), Math.hypot(c[0] - b[0], c[1] - b[1])];
    const r = Math.min(RADIUS, l1 / 2, l2 / 2);
    const p1 = [b[0] - ((b[0] - a[0]) / l1) * r, b[1] - ((b[1] - a[1]) / l1) * r];
    const p2 = [b[0] + ((c[0] - b[0]) / l2) * r, b[1] + ((c[1] - b[1]) / l2) * r];
    d += ` L${p1} Q${b} ${p2}`;
  }
  return `${d} L${turns.at(-1)}`;
}

// Draws the nodes of `net`, as `layout` returns it, into `box`. A node keeps
// its button from one drawing to the next, so that both clicks of a double
// click reach the same button. `text(node)` returns {title, failed, count, detail,
// bad, tooltip} of a node; `click(node, event)` and `open(node)` of the latest
// drawing handle a click and a double click. What lies outside the rows of the
// chain has the class `beyond`.
export function drawNetwork(box, net, {text, click, open}) {
  const {x, y} = geometry(net);
  const {routes, width} = route(net);
  const height = expandedHeight(net);
  const drawing = box.firstElementChild ?? box.appendChild(h('div', {class: 'net-drawing'}));
  drawing.style.width = `${width}px`;
  drawing.style.height = `${height}px`;
  const kept = new Map([...drawing.querySelectorAll('.net-node')].map((b) => [b.dataset.key, b]));
  const beyond = (n) => n.row >= net.rows;
  const byKey = new Map(net.nodes.map((n) => [n.key, n]));
  const onNode = (handle) => (event) => {
    const node = byKey.get(event.target.closest('.net-node')?.dataset.key);
    if (node) handle(node, event);
  };
  drawing.onclick = onNode(click);
  drawing.ondblclick = onNode(open);

  // The lines of each source on their casings, of the colour of the header,
  // so that a line of another source that crosses them shows a gap, and the
  // lines of one source join where they split. The lines of the chain come
  // after all others, so that no other line crosses over them.
  const lines = s('svg', {width, height, 'aria-hidden': 'true'});
  const groups = Object.groupBy(routes, (e) => `${e.chain} ${e.from}`);
  for (const here of Object.values(groups).toSorted((p, q) => p[0].chain - q[0].chain)) {
    const drawn = here.map((e) => {
      const hidden = (beyond(byKey.get(e.from)) || beyond(byKey.get(e.to))) && 'beyond';
      return {d: pathOf(e.points), hidden, classes: [e.chain && 'chain', e.dashed && 'dashed', e.chosen && 'chosen', hidden]};
    });
    lines.append(
      ...drawn.map(({d, hidden}) => s('path', {d, class: ['casing', hidden].filter(Boolean).join(' ')})),
      ...drawn.map(({d, classes}) => s('path', {d, class: classes.filter(Boolean).join(' ')})),
    );
  }

  const buttons = net.nodes.map((n) => {
    const button = kept.get(n.key) ?? h('button', {type: 'button', 'data-key': n.key});
    button.style.width = `${NODE.width}px`;
    button.style.height = `${NODE.height}px`;
    button.style.left = `${x(n.column)}px`;
    button.style.top = `${y(n.row)}px`;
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
  const labels = net.columns.map((titles, i) => h('span', {class: 'net-column beyond', 'aria-hidden': 'true', style: `left: ${x(i) + 4}px; top: ${y(net.size.rows) + 6}px; max-width: ${COLUMN - 8}px`, text: titles.join(' · ')}));
  drawing.replaceChildren(lines, ...buttons, ...labels);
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
