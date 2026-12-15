// The header: the link to the workspaces, the application, the texts and
// clicks of the network (drawn by network.js), the panel of the node
// selected, and "+ Export"; and the title of the browser tab.
import {$, closeMenus, get, h, openMenu, redraw} from './dom.js';
import {EXPORT, collapsedHeight, drawNetwork, expandedHeight, layout, markNetwork} from './network.js';
import {batchUrl, countsOf, placedPath, readsOf, remember, root, totalOf, view} from './view.js';
import {pageUrl, queued, request} from './server.js';
import {openNewBatch, pills, rowsFrom, unmetLines} from './batches.js';
import {showTab} from './pane.js';

// The functions of the page object of app.js that this module calls (see
// `wireHeader`).
let choose;
let show;

function wireHeader(page) {
  ({choose, show} = page);
}

// The link to the page that lists the workspaces, if the server names one.
async function linkHome() {
  const {ok, body} = await get('home', root()).catch(() => ({ok: false}));
  if (!ok || body.url === null) return;
  $('home').href = new URL(body.url, root()).href;
  $('home').hidden = false;
}

// The workspace in the header, or the application in a workspace without a
// title, with its proposal and its number of batches; and the workspace and
// the application in the browser tab: as the list of batches `listed` states
// them; blank if null.
function showNames(listed) {
  const {application = '', workspace = '', proposal = null, rows = []} = listed ?? {};
  $('workspace').textContent = workspace || application;
  $('workspace-line').hidden = !listed;
  $('proposal').textContent = proposal ? `Proposal ${proposal}` : '';
  $('proposal').hidden = !proposal;
  const batches = rows.length === 1 ? '1 batch' : `${rows.length} batches`;
  $('see-batches').textContent = rows.length === 1 ? 'See 1 batch' : `See all ${batches}`;
  $('n-batches').textContent = batches;
  document.title = [workspace, application].filter(Boolean).join(' · ');
}

// At most this many labels of batches shown are stored, the latest first.
const RECENT = 50;

let selectedNode = null; // the key of the node selected in the network

// Draws the header for `state`. The `first` state of a batch selects the
// batch shown and scrolls its pill into view.
function renderHeader(state, first) {
  if (first) selectedNode = state.label;
  shownNow(state.label, state.batches);
  renderNetwork();
  if (first) revealShown();
}

// Stores that the batch `label` is shown, and the batches that it is placed
// under, directly or through others, as shown just before it. Forgets the
// batches that are no longer among `batches`.
function shownNow(label, batches) {
  const path = placedPath(label, batches);
  const recent = [...path, ...view.recent.filter((l) => !path.includes(l) && batches.some((b) => b.label === l))].slice(0, RECENT);
  if (JSON.stringify(recent) === JSON.stringify(view.recent)) return;
  view.recent = recent;
  remember();
}

// The network in the header (network.js). Collapsed, the header shows the
// rows of the chain; expanded, it drops down over the page with every row and
// the panel of the node selected.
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
  if (!net.nodes.some((n) => n.key === selectedNode)) selectedNode = state.label;
  const texts = Object.fromEntries(net.nodes.map((n) => [n.key, nodeText(n)]));
  const box = $('network');
  redraw(box, {net, texts}, (el, drawn) => drawNetwork(el, drawn.net, {text: (n) => drawn.texts[n.key], click: clickNode, open: openNode}));
  markNetwork(box, {shown: state.label, selected: selectedNode, expanded: view.expanded, opens: view.page === 'rows'});
  document.body.style.setProperty('--header', `${collapsedHeight(net)}px`);
  document.querySelector('header.top').style.height = view.expanded ? `${expandedHeight(net)}px` : '';
  if (!view.expanded) box.scrollTop = 0; // the rows of the chain, also after a scroll down while expanded
  drawPanel(net.nodes.find((n) => n.key === selectedNode));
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
  const n = countsOf(batch.label);
  const total = totalOf(n);
  const uncounted = counts?.failed[batch.label];
  const read = batch.export && titleOf(Object.values(batch.upstream)[0]);
  const words = n === null ? '' : total ? Object.entries(n).filter(([s]) => s !== 'failed').map(([s, k]) => `${k} ${s}`).join(' · ') : 'no rows';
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
  const from = rowsFrom(readsOf(batch, batches), false).join('');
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
  collapsedByClick = view.expanded && shown && selectedNode === node.key;
  if (collapsedByClick) return expand(false);
  if (!view.expanded && node.batch && (!shown || view.page === 'batches')) return choose(node.key);
  selectedNode = node.key;
  expand(true);
}

// A double click on another batch of the expanded network shows its rows. On
// the batch shown it leaves the network expanded, also where its first click
// collapsed it.
function openNode(node) {
  if (node.key === view.state.label) return collapsedByClick && expand(true);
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

// What the panel beside the expanded network shows of `node`: for a batch,
// what the list states of it, its counts, the unmet needs of its workflow,
// Show rows, and "+ Export" if it is the batch shown; for a placeholder, what
// it would read, the unmet needs of its workflow, and the button that makes
// it. The counts are in the facts and not in the actions, so that an open
// menu "+ Export" stays open while rows run.
function panelOf({key, batch, placeholder}) {
  const {state, counts} = view;
  if (batch) {
    const shown = batch.label === state.label;
    return {
      facts: {
        title: batch.title,
        workflow: batch.workflow,
        from: readsOf(batch, state.batches),
        proposal: batch.proposal,
        summary: counts?.summaries[batch.label] ?? null,
        counts: countsOf(batch.label) ?? {},
        unmet: counts?.unmet[batch.spec] ?? [],
        description: batch.description,
      },
      actions: {show: batch.label, here: shown && view.page === 'rows', exports: shown ? state.export_methods : []},
    };
  }
  const after = state.batches.find((b) => b.label === placeholder.after);
  return {
    facts: {
      title: `+ ${placeholder.workflow}`,
      workflow: 'not made yet',
      of: key === EXPORT ? after.title : null,
      source: key === EXPORT ? null : `${placeholder.source}${after ? ` of ${after.title}` : ''}`,
      unmet: counts?.unmet[placeholder.spec] ?? [],
    },
    actions: key === EXPORT ? {exports: state.export_methods} : {make: [placeholder.spec, placeholder.after]},
  };
}

function drawFacts(el, f) {
  const fact = (name, ...value) => h('div', {class: 'fact'}, h('span', {class: 'fact-name', text: name}), h('span', {}, ...value));
  el.replaceChildren(
    ...[
      h('div', {class: 'panel-head'}, h('h2', {text: f.title}), h('span', {class: 'workflow', text: f.workflow})),
      f.from && fact('Rows from', ...rowsFrom(f.from)),
      f.of && fact('Of', f.of),
      f.source && fact('Rows from', f.source),
      f.proposal && fact('Proposal', f.proposal),
      f.summary && fact('Summary', f.summary),
      f.counts && h('div', {class: 'panel-counts'}, pills(f.counts)),
      h('ul', {class: 'unmet'}, unmetLines(f.unmet)),
      f.description && h('p', {class: 'hint description', text: f.description}),
    ].filter(Boolean),
  );
}

function drawActions(el, a) {
  el.replaceChildren(
    ...[
      a.show && h('button', {type: 'button', class: 'primary', 'data-key': 'show', disabled: a.here, text: a.here ? 'Shown' : 'Show rows', onclick: () => choose(a.show)}),
      a.make && h('button', {type: 'button', class: 'primary', 'data-key': 'new', text: 'New batch…', onclick: () => newBatch(...a.make)}),
      ...exportMenu(a.exports ?? []),
    ].filter(Boolean),
  );
}

// "New batch…" of the placeholder of `spec` after `after`, as the latest
// count states it: the server may choose another source or read with each
// count. The network stays open until the form shows or the sources failed
// to load, so that the click has a visible effect at once.
async function newBatch(spec, after) {
  const {source, read} = view.counts.placeholders.find((p) => p.spec === spec && p.after === after);
  await openNewBatch(spec, {source, upstream: read ? {[read]: after} : {}}, true);
  expand(false);
}

function drawPanel(node) {
  const panel = $('network-panel');
  panel.hidden = !view.expanded;
  if (!view.expanded) return;
  if (!panel.firstElementChild) panel.replaceChildren(h('div', {class: 'panel-info'}), h('div', {class: 'panel-actions'}));
  const {facts, actions} = panelOf(node);
  redraw(panel.children[0], facts, drawFacts);
  redraw(panel.children[1], actions, drawActions);
}

// "+ Export ▾": a menu of the export methods offered, none if there is none.
function exportMenu(methods) {
  if (!methods.length) return [];
  const entries = methods.map(({method, title}) => h('button', {type: 'button', role: 'menuitem', 'data-export': method, text: title, onclick: () => makeExport(method)}));
  const menu = h(
    'div',
    {class: 'menu export-menu'},
    h('button', {type: 'button', class: 'menu-button', 'data-key': 'export', 'aria-haspopup': 'true', onclick: () => openMenu(menu)}, '+ Export ', h('span', {class: 'caret', 'aria-hidden': 'true', text: '▾'})),
    h('div', {class: 'menu-items', role: 'menu', hidden: true}, entries),
  );
  return [menu];
}

// Makes the export batch of the batch shown by `method`, and shows it: in
// the tab Settings if its settings are rejected, such as without an owner.
async function makeExport(method) {
  closeMenus();
  expand(false);
  const page = pageUrl();
  const made = await queued(() => request('exports', {body: {method}, page}));
  if (!made || page !== pageUrl()) return;
  if ((await show(batchUrl(made.label), 'rows', 'pushState')) && view.state.settings_problem) showTab('settings');
}

export {wireHeader, linkHome, showNames, renderHeader, renderNetwork, expand, revealShown};
