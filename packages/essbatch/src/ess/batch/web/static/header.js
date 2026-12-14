// The header: the texts and clicks of the network (drawn by network.js), the
// panel of the node selected, and "+ Export".
import {$, h, openMenu} from './dom.js';
import {EXPORT, collapsedHeight, drawNetwork, expandedHeight, layout, markNetwork} from './network.js';
import {CHIPS, batchUrl, remember, shownLabel, view} from './view.js';
import {pageUrl, queued, request} from './server.js';
import {newBatchOf, pills, rowsFrom, unmetLines} from './batches.js';
import {showTab} from './pane.js';

// The functions of the page object of app.js that this module calls (see
// `wireHeader`).
let choose;
let show;

function wireHeader(page) {
  ({choose, show} = page);
}

// At most this many labels of batches shown are stored, the latest first.
const RECENT = 50;

// Stores that the batch `label` is shown, and the batches that it is placed
// under, directly or through others, as shown just before it. Forgets the
// batches that are no longer among `batches`.
function shownNow(label, batches) {
  const above = new Map(batches.map((b) => [b.label, b.placed_under]));
  const path = [label];
  for (let at = above.get(label); at; at = above.get(at)) path.push(at);
  const recent = [...path, ...view.recent.filter((l) => !path.includes(l) && above.has(l))].slice(0, RECENT);
  if (JSON.stringify(recent) === JSON.stringify(view.recent)) return;
  view.recent = recent;
  remember();
}

// The least height of the expanded header, in px, so that the panel beside
// the network has room for the facts of a batch and its buttons.
const PANEL_HEIGHT = 290;

// The network in the header (network.js), drawn again only when what it
// shows changes. Collapsed, the header shows the rows of the chain; expanded,
// it drops down over the page with every row and the panel of the node
// selected. A change of the batch shown scrolls its pill into view.
function renderNetwork() {
  const {state} = view;
  if (!state) return;
  const net = layout({
    batches: state.batches,
    columns: state.network.columns,
    exportColumn: state.network.export_column,
    placeholders: view.counts?.placeholders ?? [],
    shown: state.label,
    recent: view.recent,
    exportable: state.export_methods.length > 0,
  });
  if (!net.nodes.some((n) => n.key === view.node)) view.node = state.label;
  const texts = new Map(net.nodes.map((n) => [n.key, nodeText(n)]));
  const box = $('network');
  const drawn = JSON.stringify([net, [...texts]]);
  if (drawn !== box.drawn) {
    box.drawn = drawn;
    drawNetwork(box, net, {text: (n) => texts.get(n.key), click: clickNode, open: openNode});
  }
  markNetwork(box, {shown: state.label, selected: view.node, expanded: view.expanded, opens: view.page === 'rows'});
  if (box.revealed !== state.label) {
    box.revealed = state.label;
    revealShown();
  }
  document.body.style.setProperty('--header', `${collapsedHeight(net)}px`);
  document.querySelector('header.top').style.height = view.expanded ? `${Math.max(expandedHeight(net), PANEL_HEIGHT)}px` : '';
  if (!view.expanded) box.scrollTop = 0; // the rows of the chain, also after a scroll down while expanded
  drawPanel(net.nodes.find((n) => n.key === view.node));
}

// Scrolls the network sideways, if needed, so that the pill of the batch
// shown is in view.
const revealShown = () => $('network').querySelector('.net-node.shown')?.scrollIntoView({inline: 'nearest', block: 'nearest'});

// What the pill of `node` shows. A batch: its title, its failed rows, its
// count of rows (done/all for an export batch); below them why it was not
// counted, else for an export batch the batch it reads, else its summary,
// else its counts in words. A placeholder: "+ <workflow>", and below it the
// batch it would read.
function nodeText({batch, placeholder}) {
  const {state, counts} = view;
  const titleOf = (label) => state.batches.find((b) => b.label === label)?.title;
  if (placeholder) {
    const after = titleOf(placeholder.after);
    return {title: `+ ${placeholder.workflow}`, detail: after ? `after ${after}` : ''};
  }
  const n = (batch.label === state.label ? state.counts : counts?.rows[batch.label]) ?? null;
  const statuses = CHIPS.filter((s) => s !== 'all' && n?.[s]);
  const total = statuses.reduce((sum, s) => sum + n[s], 0);
  const uncounted = counts?.failed[batch.label];
  const read = batch.export && titleOf(Object.values(batch.upstream)[0]);
  const words = n === null ? '' : total ? statuses.filter((s) => s !== 'failed').map((s) => `${n[s]} ${s}`).join(' · ') : 'no rows';
  return {
    title: shortTitle(batch, state.batches),
    failed: n?.failed ? `${n.failed} failed` : '',
    count: n === null ? '' : batch.export ? `${n.done ?? 0}/${total}` : String(total),
    detail: uncounted ?? (batch.export ? (read ? `of ${read}` : '') : (counts?.summaries[batch.label] ?? words)),
    bad: Boolean(uncounted),
    tooltip: tooltipOf(batch, state.batches),
  };
}

// The title of `batch`; of an export batch without the title of its batch
// read before it, such as "Files export 2" for "I(Q): Files export 2".
function shortTitle(batch, batches) {
  const read = batches.find((b) => b.label === Object.values(batch.upstream)[0]);
  const before = read && `${read.title}: `;
  return batch.export && before && batch.title.startsWith(before) ? batch.title.slice(before.length) : batch.title;
}

// The tooltip of a pill: the title, workflow, row source and proposal.
function tooltipOf(batch, batches) {
  const from = rowsFrom(batch, batches, false).join('');
  const lines = [batch.title, batch.workflow && `Workflow: ${batch.workflow}`, from && `Rows from: ${from}`, batch.proposal && `Proposal: ${batch.proposal}`];
  return lines.filter(Boolean).join('\n');
}

// A click on a node. Collapsed, a click on another batch shows its rows, and
// so does one on the batch shown in the Batches view; otherwise the network
// expands and the node is selected. Expanded, a click selects; on the batch
// shown once selected, it collapses.
let collapsedByClick = false; // whether the last click on a node collapsed the network
function clickNode(node, event) {
  if (event.detail > 1) return; // the second click of a double click: see `openNode`
  const shown = node.key === view.state.label;
  collapsedByClick = view.expanded && shown && view.node === node.key;
  if (collapsedByClick) return expand(false);
  if (!view.expanded && node.batch && (!shown || view.page === 'batches')) return choose(node.key);
  view.node = node.key;
  expand(true);
}

// A double click on another batch of the expanded network shows its rows. On
// the batch shown it leaves the network expanded, also where its first click
// collapsed it.
function openNode(node) {
  if (node.key === shownLabel()) return collapsedByClick && expand(true);
  if (view.expanded && node.batch) choose(node.key);
}

// Expands or collapses the network. Collapsing brings the pill of the batch
// shown into view, also after a sideways scroll while expanded, and moves a
// focus in what it hides to that pill.
function expand(open) {
  const focus = document.activeElement;
  view.expanded = open;
  remember();
  renderNetwork();
  if (open) return;
  revealShown();
  if (focus?.closest('#network-panel, .net-node.beyond')) $('network').querySelector('.net-node.shown')?.focus();
}

// The panel of `node` beside the expanded network: for a batch, what the list
// states of it, its counts, the unmet needs of its workflow, Show rows, and
// "+ Export" if it is the batch shown; for a placeholder, what it would read,
// the unmet needs of its workflow, and the button that makes it.
function drawPanel(node) {
  const panel = $('network-panel');
  panel.hidden = !view.expanded;
  if (!view.expanded) return;
  const {state} = view;
  const {batch, placeholder} = node;
  const after = placeholder && state.batches.find((b) => b.label === placeholder.after);
  const fact = (name, ...value) => h('div', {class: 'fact'}, h('span', {class: 'fact-name', text: name}), h('span', {}, ...value));
  let info;
  let actions;
  if (batch) {
    const n = batch.label === state.label ? state.counts : view.counts?.rows[batch.label];
    const from = rowsFrom(batch, state.batches);
    const summary = view.counts?.summaries[batch.label];
    info = [
      h('div', {class: 'panel-head'}, h('h2', {text: batch.title}), h('span', {class: 'workflow', text: batch.workflow})),
      from.length > 0 && fact('Rows from', ...from),
      batch.proposal && fact('Proposal', batch.proposal),
      summary && fact('Summary', summary),
      h('div', {class: 'panel-counts'}, pills(n ?? {})),
      h('ul', {class: 'unmet'}, unmetLines(batch.spec)),
      batch.description && h('p', {class: 'hint description', text: batch.description}),
    ];
    const here = batch.label === state.label && view.page === 'rows';
    actions = [
      h('button', {type: 'button', class: 'primary', disabled: here, text: here ? 'Shown' : 'Show rows', onclick: () => choose(batch.label)}),
      ...(batch.label === state.label ? exportMenu(state.export_methods) : []),
    ];
  } else {
    info = [
      h('div', {class: 'panel-head'}, h('h2', {text: `+ ${placeholder.workflow}`}), h('span', {class: 'workflow', text: 'not made yet'})),
      node.key === EXPORT ? fact('Of', after.title) : fact('Rows from', placeholder.source, after ? ` of ${after.title}` : ''),
      h('ul', {class: 'unmet'}, unmetLines(placeholder.spec)),
    ];
    // The server may choose another source or read with each count, so the
    // button reads the placeholder when clicked.
    const now = () => view.counts.placeholders.find((p) => p.spec === placeholder.spec && p.after === placeholder.after);
    actions = node.key === EXPORT ? exportMenu(state.export_methods) : [h('button', {type: 'button', class: 'primary', text: 'New batch…', onclick: () => { expand(false); newBatchOf(now()); }})];
  }
  // The facts and the buttons are each drawn again only on a change of their
  // own, so that the focus on a button and an open menu stay. A focus on a
  // link of the facts goes to the same link of the facts drawn again.
  if (!panel.firstElementChild) panel.replaceChildren(h('div', {class: 'panel-info'}), h('div', {class: 'panel-actions'}));
  const [said, buttons] = panel.children;
  const facts = h('div', {class: 'panel-info'}, info);
  if (facts.outerHTML !== said.outerHTML) {
    const focused = [...said.querySelectorAll('a')].indexOf(document.activeElement);
    said.replaceWith(facts);
    if (focused >= 0) facts.querySelectorAll('a')[focused]?.focus({preventScroll: true});
  }
  const acts = JSON.stringify([node.key, view.page, state.label, state.export_methods]);
  if (acts !== panel.drawn) {
    panel.drawn = acts;
    buttons.replaceChildren(...actions);
  }
}

// "+ Export ▾": a menu of the export methods offered, none if there is none.
function exportMenu(methods) {
  if (!methods.length) return [];
  const entries = methods.map(({method, title}) => h('button', {type: 'button', role: 'menuitem', 'data-export': method, text: title, onclick: () => makeExport(method)}));
  const menu = h(
    'div',
    {class: 'menu export-menu'},
    h('button', {type: 'button', class: 'menu-button', 'aria-haspopup': 'true', onclick: () => openMenu(menu)}, '+ Export ', h('span', {class: 'caret', 'aria-hidden': 'true', text: '▾'})),
    h('div', {class: 'menu-items', role: 'menu', hidden: true}, entries),
  );
  return [menu];
}

// Makes the export batch of the batch shown by `method`, and shows it: in
// the tab Settings if its settings are rejected, such as without an owner.
async function makeExport(method) {
  document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
  expand(false);
  const page = pageUrl();
  const made = await queued(() => request('exports', {body: {method}, page}));
  if (!made || page !== pageUrl()) return;
  if ((await show(batchUrl(made.label), 'rows', 'pushState')) && view.state.settings_problem) showTab('settings');
}

export {wireHeader, shownNow, renderNetwork, expand, revealShown};
