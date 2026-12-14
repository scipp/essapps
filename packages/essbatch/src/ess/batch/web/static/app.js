// The page of a batch, at batches/<label>/. The server holds the rows, the
// settings and the results. The page draws the state the server sends and
// posts what a person does. Each action returns the state after it, and a
// poll every second shows results as they arrive. The page stores only view
// choices (see `remember`). The document loads once: a change of batch, by
// the list of batches, Back or Forward, happens in place (see `show`). The
// root without a batch, and the page of a batch that cannot be shown, show
// the workspace instead (see `showWorkspace`).
import {h, get, post, query, save, toast} from './dom.js';
import {Grid, capitalized, cellColumns, statusClass, statusColumn, titled} from './tables.js';
import {renderForm, summary} from './form.js';
import {fillList, headerFields, headerOf, listRow, onChoose} from './list.js';
import {EXPORT, collapsedHeight, drawNetwork, expandedHeight, layout, markNetwork} from './network.js';

const $ = (id) => document.getElementById(id);

// The label of the batch whose page is shown; undefined at the root.
function shownLabel() {
  const found = location.pathname.match(/\/batches\/([^/]+)\/$/);
  return found ? decodeURIComponent(found[1]) : undefined;
}
const root = () => new URL(shownLabel() ? '../../' : './', location.href).href;
const batchUrl = (label) => new URL(`batches/${encodeURIComponent(label)}/`, root()).href;

// What the page stores in `sessionStorage`, so that a reload, or a return to
// a batch, shows the same: for the workspace, the view, the tab of the right
// pane, the labels of the batches shown, the latest first, and whether the
// network in the header is expanded; for each
// batch, the filter, the selection, the sort, the title of the view of the
// results chosen ('' for the first), and the scales of the axes a person
// chose, by view title, such as {Transmission: {y: 'log'}}.
const WORKSPACE = ['page', 'tab', 'recent', 'expanded'];
const BATCH = ['filter', 'selected', 'sort', 'resultView', 'scales'];
const batchView = () => ({filter: 'all', selected: [], sort: [], resultView: '', scales: {}, ...remembered(location.pathname, BATCH)});

const view = {
  state: null,
  page: 'rows',
  tab: 'result',
  recent: [],
  expanded: false,
  ...remembered(new URL(root()).pathname, WORKSPACE),
  ...batchView(),
  plotted: null, // what the plot shows, to fetch it again only on a change
  zoom: 1, // a new value forgets the zoom of the plot; Plotly ignores 0
  legend: {colors: {}, row: null}, // the colours of the curves drawn, as `api/plot` answers
  detail: '', // what the row tab shows, to draw it again only on a change
  dismissed: '', // the submit errors whose message was closed
  batchData: null, // the list of batches last shown
  counts: null, // the counts of the rows of each batch, once counted
  node: null, // the key of the node selected in the network
  columns: '', // the notes and the columns that the grid of the rows shows
};
let rows; // the Grid of the rows

function remembered(path, names) {
  try {
    const kept = JSON.parse(sessionStorage.getItem(`batch-view ${path}`)) ?? {};
    return Object.fromEntries(names.filter((name) => name in kept).map((name) => [name, kept[name]]));
  } catch {
    return {};
  }
}

function remember() {
  const pick = (names) => JSON.stringify(Object.fromEntries(names.map((name) => [name, view[name]])));
  try {
    sessionStorage.setItem(`batch-view ${new URL(root()).pathname}`, pick(WORKSPACE));
    if (shownLabel()) sessionStorage.setItem(`batch-view ${location.pathname}`, pick(BATCH));
  } catch {
    // Without storage, the view resets at a reload; nothing else fails.
  }
}

const count = (n) => `${n} ${n === 1 ? 'row' : 'rows'}`;

// Talking to the server

// The page shown, whose API the requests go to, and the count of changes of
// batch (see `show`). A state that arrives after a change belongs to the
// batch before and is not drawn.
let here = location.href;
let changes = 0;

// Runs `task` after the actions sent before it, so that the server receives
// them in the order a person did them, such as an edit at the blur of an
// input and the click on Apply that moved the focus.
let queue = Promise.resolve();
function queued(task) {
  const done = queue.then(task);
  queue = done.catch(() => {});
  return done;
}

// Requests `url` of the page at `page`, a POST if `body` is given. Returns the
// parsed body, or null after `say` showed what went wrong. The response is
// also dropped, with no message, if a newer request of its `kind` was sent
// meanwhile or the batch changed (see `show`), or if `fresh()` returns false.
const sent = {};
async function request(url, {body, kind, fresh = () => true, say = showMessage, page = here} = {}) {
  const asked = kind && (sent[kind] = (sent[kind] ?? 0) + 1);
  let response;
  try {
    response = body === undefined ? await get(url, page) : await post(url, body, page);
  } catch {
    say('The server does not answer, so this was not done. Try again when it is back.');
    return null;
  }
  if ((kind && sent[kind] !== asked) || !fresh()) return null;
  if (response.ok) return response.body;
  say(response.body?.message ?? `The server answered ${response.status}.`);
  return null;
}

// Posts an action to the batch shown now, even if the page shows another
// batch when the queue reaches it. Draws the state returned, or has `say`
// show what went wrong. Returns whether it was done, or null if the page
// shows another batch since.
function act(url, body = {}, say = showMessage) {
  const [page, at, title] = [here, changes, view.state?.title];
  // An error that arrives after a change of batch belongs to the batch
  // before: the page's message shows it, with the title of that batch.
  const said = (text) => (at === changes ? say(text) : showMessage(`${title}: ${text}`));
  return queued(() => perform(url, body, said, page, at));
}

async function perform(url, body, say, page, at) {
  const state = await request(url, {body, say, page});
  if (at !== changes) return null;
  if (!state) {
    await refresh().catch(() => {});
    return false;
  }
  hideMessage();
  render(state);
  if (state.notice) toast(state.notice);
  return true;
}

// Saves a file of the batch shown. The request waits in the queue, so that
// the file includes the actions sent before, such as an edit at the blur
// that the click caused.
async function download(url, name, body) {
  const page = here;
  const file = await queued(() => request(url, {body, page}));
  if (file) save(file, name);
}

class Offline extends Error {}
class Unshown extends Error {}

// Fetches and draws the state of the batch shown. A state that arrives after
// a change of batch is dropped.
async function refresh() {
  const at = changes;
  const after = view.state ? {after: view.state.revision, start: view.state.start} : {};
  const response = await get(`state?${query(after)}`, here).catch(() => null);
  if (at !== changes) return;
  if (!response) throw new Offline('The server does not answer.');
  if (response.status === 204) return;
  if (!response.ok) {
    const message = response.body?.message ?? `The server answered ${response.status}.`;
    // 404: the batch was removed, such as on another page.
    throw view.state && response.status !== 404 ? new Offline(message) : new Unshown(message);
  }
  render(response.body);
}

// Polls the state every second, with a banner while the server does not
// respond. If the server rejects the first state, or the batch is gone, the
// page shows why, and the batches. A change of batch starts a
// poll of its own and ends this one, so that one poll runs at a time.
async function poll(at = changes) {
  if (at !== changes) return;
  let again = true;
  try {
    await refresh();
    $('offline').hidden = true;
  } catch (error) {
    if (error instanceof Unshown) {
      again = false;
      showWorkspace(error.message);
    } else if (error instanceof Offline) {
      $('offline').textContent = `${error.message} The page tries again every second; what it shows may be old.`;
      $('offline').hidden = false;
      // No first state yet: show the Batches view, and nothing of the batch
      // before, until it arrives. `view.page`, the view chosen,
      // stays.
      if (!view.state) {
        document.body.inert = false;
        document.body.classList.add('no-batch');
        showPage('batches', false);
        if (view.batchData) showNames(view.batchData);
        else document.title = $('title').textContent = '';
      }
    } else throw error;
  } finally {
    if (again) setTimeout(() => poll(at), 1000);
  }
}

// Messages

let shownMessage = '';
function showMessage(title, items = [], key = '') {
  $('message').querySelector('.message-text').replaceChildren(
    h('div', {}, h('strong', {text: title}), items.length > 0 && h('ul', {}, items.map((text) => h('li', {text})))),
  );
  shownMessage = key;
  $('message').hidden = false;
}

function hideMessage() {
  $('message').hidden = true;
  shownMessage = '';
}

// Showing the state

function render(state) {
  const old = view.state;
  if (old && state.start !== old.start) return location.reload();
  if (old && state.revision < old.revision) return;
  view.state = state;
  const built = !rows;
  if (built) build(state);
  if (!old) {
    // Show the view chosen, also after the page showed no batch while the
    // server did not respond.
    if (built || document.body.classList.contains('no-batch')) {
      showPage(view.page);
    }
    document.body.classList.remove('no-batch');
    document.body.inert = false;
    if (settingsIfRejected === changes) {
      settingsIfRejected = -1;
      if (state.settings_problem) showTab('settings');
    }
  }
  shownNow(state.label, state.batches);
  renderNetwork();
  renderAction(state.action, state.action.settings_changed);
  renderChips(state.counts);
  if (old?.action.running && !state.action.running) {
    const ended = ['done', 'settings changed', 'failed', 'cancelled'].filter((s) => state.counts[s]).map((s) => `${state.counts[s]} ${s}`);
    toast(`${VERBING[state.action.verb]} ended: ${ended.join(', ')}.`);
  }
  showColumns(state);
  // The first state of a batch replaces the rows of the batch before.
  rows.update(state.rows, old ? undefined : {selected: view.selected, filter: view.filter, sort: view.sort});
  showBatches({application: state.application, workspace: state.workspace, rows: state.batches});
  renderSubmitErrors(state.submit_errors);
  renderFollow(state.follow);
  $('files-problem').hidden = !state.files_problem;
  $('files-problem').textContent = $('files-problem').title = state.files_problem ?? '';
  // The button that may end the problem shows its label beside it.
  $('relist').querySelector('.label').hidden = !state.files_problem;
  renderSettings(state);
  renderBatch(state);
  renderOutputsOf(state);
  renderSelection();
  if (view.tab === 'row') loadRow();
}

// The columns of the grid of the rows, and the editable ones by field.
function gridColumns(state) {
  const named = {
    title: 'Name',
    field: 'name',
    minWidth: 160,
    widthGrow: 1.7,
    tooltip: (event, cell) => cell.getValue(),
  };
  const notes = cellColumns(state.notes, {current: () => view.state.notes, say: showMessage});
  const cells = cellColumns(state.columns, {
    current: () => view.state.columns,
    say: showMessage,
    // A column that the source fills stays a column: its rows are incomplete until their runs arrive.
    menu: (column) => (column.from_source ? [] : [{label: 'Make this a setting', action: () => makeSetting(column)}]),
  });
  // An output of text or a number, such as the identity of a dataset that an export made.
  const outputs = state.output_columns.map((column) => ({
    ...titled(column.title),
    field: `outputs.${column.name}`,
    minWidth: 120,
    headerSort: false,
    headerTooltip: column.description ?? '',
    tooltip: (event, cell) => cell.getValue(),
  }));
  return {
    columns: [named, ...notes, ...cells, statusColumn, ...outputs],
    edits: Object.fromEntries([...state.notes, ...state.columns].map((c) => [`cells.${c.name}.value`, c])),
  };
}

// Sets the columns of the grid if they changed, such as after a table file is
// loaded. The first call only records them, since `build` sets them.
function showColumns(state) {
  // Options are not compared: an editor reads them when it opens (`current`).
  const shown = JSON.stringify(
    [state.notes, state.columns, state.output_columns].map((columns) =>
      columns.map((c) => [c.name, c.title, c.description, c.editor?.type, c.default, c.default_full_text, c.from_source]),
    ),
  );
  if (shown === view.columns) return;
  const first = view.columns === '';
  view.columns = shown;
  if (first) return;
  const {columns, edits} = gridColumns(state);
  rows.setColumns(columns, edits);
}

const NO_ROWS = 'No rows. Add a row, or load a table from the Files menu.';

function build(state) {
  rows = new Grid($('rows'), {
    ...gridColumns(state),
    placeholder: NO_ROWS,
    edit: (keys, column, value) => act('cells', {keys, column, value}),
    select: (keys) => {
      view.selected = keys;
      remember();
      renderSelection();
      if (view.tab === 'row') loadRow();
    },
    sorted: (sort) => {
      view.sort = sort;
      remember();
    },
  });
  showTab(view.tab);
}

// Downloads the results of `rows` in `format` as a zip, after a confirmation
// if some are outdated.
function downloadResults(rows, format) {
  const done = rows.filter((row) => row.result);
  const old = done.filter((row) => row.result === 'outdated').length;
  const question = `${old} of the ${done.length} results are outdated: they may not match the settings, the cells or the workflow now. Download them anyway?`;
  if (old && !confirm(question)) return;
  download('results.zip', `results-${format}.zip`, {keys: done.map((row) => row.key), format});
}

// `listed` comes with each state, or from api/batches on the page without a
// batch.
function showBatches(listed) {
  view.batchData = listed;
  showNames(listed);
  $('n-batches').textContent = listed.rows.length;
  drawBatches();
  drawFollowChoice();
}

// Shows the application in the header, the workspace as the heading of the
// Batches view, and both in the browser tab.
function showNames({application, workspace}) {
  if (application) $('title').textContent = application;
  $('workspace-title').textContent = workspace;
  $('workspace-title').hidden = !workspace;
  document.title = [workspace, application].filter(Boolean).join(' · ');
}

// Counts the rows of each batch, for the network, the list and the unmet
// needs of the form "New batch". The next count starts 2 s after the response
// to the one before, since the server reads the state of
// every batch for a count, and the pages and Follow wait meanwhile. A failed
// count shows no counts, and says why only in the Batches view: elsewhere
// in the console. A page that shows no batch also loads the list with each
// count. Nothing counts while the browser tab is hidden.
let counting = false; // whether a count is on its way
let nextCount; // the timer of the next count
async function countBatches() {
  clearTimeout(nextCount);
  if (counting || document.hidden) return;
  counting = true;
  const listed = document.body.classList.contains('no-batch') && (await request('batches'));
  if (listed) showBatches(listed);
  const say = view.page === 'batches' ? showMessage : (text) => console.warn(text);
  view.counts = await request('batches/counts', {say});
  counting = false;
  drawBatches();
  drawFormUnmet();
  renderNetwork();
  nextCount = setTimeout(countBatches, 2000);
}

// Where the rows of `batch` come from, as nodes: the name of its row source
// and a link to each batch of `batches` that the source reads, or with
// `linked` false its title. None for a batch made without a row source.
function rowsFrom(batch, batches, linked = true) {
  if (!batch?.row_source) return [];
  const source = batch.export ? EXPORTS[batch.export] : batch.row_source;
  const read = Object.values(batch.upstream).map((label) => {
    const upstream = batches.find((b) => b.label === label);
    if (!upstream) return 'a removed batch';
    if (!linked) return upstream.title;
    const open = (event) => {
      event.stopPropagation(); // a click on the row would show the batch of the row
      onChoose(() => choose(upstream.label))(event);
    };
    return h('a', {href: batchUrl(upstream.label), text: upstream.title, onclick: open});
  });
  return [source, ...read.flatMap((table, i) => [i ? ' and ' : ' of ', table])];
}

// What an export batch is, by its method, where its batch read is named.
const EXPORTS = {files: 'Files export', catalogue: 'SciCat export'};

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
    actions = node.key === EXPORT ? exportMenu(state.export_methods) : [h('button', {type: 'button', class: 'primary', text: 'New batch…', onclick: () => newBatchOf(now())})];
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

// Opens the form "New batch" for `placeholder`, with its source and the batch
// it reads, in the Batches view, as an entry of the history of its own: Back
// and Cancel return to the view before.
let newBatchEntry = false; // whether the form has an entry of the history of its own
function newBatchOf({spec, source, read, after}) {
  expand(false);
  history.pushState(null, '', location.href);
  showPage('batches');
  openNewBatch(spec, {source, upstream: read ? {[read]: after} : {}});
  newBatchEntry = true;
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
let settingsIfRejected = -1; // the change of batch after which to check
async function makeExport(method) {
  document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
  expand(false);
  const page = here;
  const made = await queued(() => request('exports', {body: {method}, page}));
  if (!made || page !== here) return;
  const shown = show(batchUrl(made.label), 'rows', 'pushState');
  settingsIfRejected = changes;
  await shown;
}

// The list of batches, with their counts or why a count failed.
// The server lists the batches in the order of the list; each row is indented
// one step for each batch that it is placed under, directly or through others.
// The rows are rebuilt only when the list changes. A count updates the cells
// in place, so that the keyboard focus, a text selection and a click are not
// lost.
function drawBatches() {
  if (!view.batchData) return;
  const above = new Map(view.batchData.rows.map((b) => [b.label, b.placed_under]));
  const rowOf = (batch) => {
    const row = listRow(
      {name: batch.label, title: batch.title, description: batch.description},
      batchUrl(batch.label),
      () => choose(batch.label),
      h('td', {class: 'n'}),
      h('td'),
      h('td', {class: 'rows-from'}, ...rowsFrom(batch, view.batchData.rows)),
      h('td', {class: 'follows', text: batch.follows ? 'follows' : ''}),
    );
    let depth = 0;
    for (let label = batch.placed_under; label; label = above.get(label)) depth += 1;
    row.classList.toggle('under', depth > 0);
    row.style.setProperty('--depth', depth);
    return row;
  };
  for (const row of fillList($('batches'), view.batchData.rows, rowOf, 'No batch yet.')) {
    const {name: label} = row.dataset;
    if (label === shownLabel()) row.setAttribute('aria-current', 'page');
    else row.removeAttribute('aria-current');
    const n = view.counts?.rows[label];
    const failed = view.counts?.failed[label];
    const counted = JSON.stringify([n, failed]);
    if (counted === row.counted) continue;
    row.counted = counted;
    const [, number, status] = row.cells;
    number.textContent = n ? count(Object.values(n).reduce((a, b) => a + b, 0)) : '';
    status.className = failed ? 'bad' : '';
    status.replaceChildren(failed ?? '', ...pills(n ?? {}));
  }
}

const pills = (n) => CHIPS.filter((s) => s !== 'all' && n[s]).map((s) => h('span', {class: `pill ${statusClass(s)}`, text: `${n[s]} ${s}`}));

// The unmet needs of the workflow `spec` (`BatchCounts.unmet`), a list item
// each, such as "Masks: needs a batch of Pixel masks or Create mask." A batch
// named links to its page.
function unmetLines(spec) {
  const link = (b) => h('a', {href: batchUrl(b.label), text: b.title, onclick: onChoose(() => choose(b.label))});
  const either = (items) => items.map((item, i) => [i > 0 && ' or ', item]);
  return (view.counts?.unmet[spec] ?? []).map((need) => {
    const said =
      need.givers.length === 0
        ? 'no workflow here gives it.'
        : need.batches.length === 0
          ? `needs a batch of ${need.givers.join(' or ')}.`
          : ['no row of ', either(need.batches.map(link)), ' has a result yet.'];
    return h('li', {}, h('b', {text: need.params.join(', ')}), ': ', said);
  });
}

// The unmet needs of the workflow chosen in "New batch", under its select;
// drawn again only on a change, so that the focus on a link stays.
function drawFormUnmet() {
  const box = $('new-unmet');
  const drawn = h('ul', {class: 'unmet', id: 'new-unmet'}, unmetLines($('new-batch').elements.spec.value));
  if (drawn.outerHTML !== box.outerHTML) box.replaceWith(drawn);
}

// A click on a batch in the list (see `onChoose` in list.js), in "Rows from"
// or in an unmet need, on Show rows, or a double click in the network,
// collapses the network and shows the rows of that batch. Back then returns
// to the view left, also if the batch was the one shown.
function choose(label) {
  if (view.expanded) expand(false);
  if (label !== shownLabel()) return show(batchUrl(label), 'rows', 'pushState');
  history.pushState(null, '', location.href);
  showPage('rows');
}

// Shows the page at `url`, of a batch or the root, in place of the page
// shown, in the view `page`, or the view shown if none. `how` is the
// `history` method that records it; none for Back and Forward, which show the
// view of their entry of the history. The root
// shows the batch that the server redirects it to, else the page without a
// batch. The grids stay and get the rows of the batch, as `render` draws a
// first state. An action sent before goes to the batch it was made for,
// including a typed value that the blur sends, and a requested file is still
// saved. Nothing of the batch before stays: the selection, the filter and the
// sort are those stored for the batch; forms, menus, dialogs and messages
// close; a response that would draw the batch before is dropped (`changes`,
// and `sent` for each `kind`). The page ignores clicks (`inert`) until the
// first state is drawn.
async function show(url, page, how) {
  document.activeElement?.blur();
  const at = ++changes;
  for (const kind in sent) sent[kind] += 1;
  document.body.inert = true;
  if (how) history[how](null, '', url);
  if (!shownLabel()) {
    const home = await fetch(location.href).catch(() => null);
    if (at !== changes) return;
    if (home?.redirected) history.replaceState(null, '', home.url);
  }
  here = location.href;
  Object.assign(view, batchView(), {state: null, node: null, plotted: null, zoom: view.zoom + 1, legend: {colors: {}, row: null}, detail: '', dismissed: ''});
  document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
  document.querySelectorAll('dialog[open]').forEach((d) => d.close());
  closeAdd();
  closeNewBatch();
  hideMessage();
  $('toast').hidden = true;
  $('batch-form').shown = null;
  $('batch-problem').textContent = '';
  showPage(page ?? view.page);
  drawBatches();
  if (shownLabel()) poll();
  else showWorkspace();
}

// The form "New batch". api/sources lists what a batch can be made from, by
// row source; the form asks for the workflow first, and offers the sources
// that fit it. The server validates the batch, and an error shows at the
// form. Opened on the page of a batch, the form starts with that batch's
// workflow, source, columns and settings, so that the next batch needs only a
// range that starts later. Opened for a placeholder of the network, the form
// chooses its workflow, its source and the batch read.
// Follow is off unless ticked, since it reduces rows at once, and a batch
// of the same source that follows reduces each new run a second time.
let choices = []; // what a new batch can be made with, as last loaded
let none = 0; // the index of the choice without a source
let sourceRows = null; // the rows of the source chosen, as last loaded
let sourcePicked = false; // whether a person chose the source: a change of workflow then keeps it
const FILE = 'file'; // the value of the choice "from a table file"

// `preset` may name the `source` and, by read, the `upstream` batch to choose.
async function openNewBatch(spec = null, preset = {}) {
  const form = $('new-batch');
  const loaded = await request('sources', {kind: 'sources'});
  if (!loaded) return;
  choices = loaded;
  none = choices.findIndex((c) => c.name === null);
  sourcePicked = false;
  form.reset();
  form.elements.source.replaceChildren();
  // The choice without a source lists every workflow.
  const workflows = choices[none].specs;
  form.elements.spec.replaceChildren(...workflows.map((s) => h('option', {value: s.name, text: s.title})));
  const first = spec ?? view.state?.header.spec;
  if (workflows.some((s) => s.name === first)) form.elements.spec.value = first;
  // The general button on the page of a batch without a source starts
  // without one.
  chooseWorkflow(Boolean(view.state) && spec === null && view.state.follow.row_source === null, preset);
  drawFollowChoice();
  $('new-problem').textContent = '';
  form.querySelector('[type=submit]').disabled = false;
  form.hidden = false;
  $('new-batch-open').hidden = true;
  form.elements.spec.focus();
}

function closeNewBatch() {
  $('new-batch').hidden = true;
  $('new-batch-open').hidden = false;
  newBatchEntry = false;
}

function cancelNewBatch() {
  const back = newBatchEntry;
  closeNewBatch();
  if (back) history.back();
}

const way = () => {
  const chosen = $('new-batch').elements.source.value;
  return chosen === FILE ? FILE : choices[chosen].name === null ? 'none' : 'source';
};
const chosenSource = () => choices[way() === FILE ? none : $('new-batch').elements.source.value];
// The workflow chosen, as the source chosen offers it: the parameters that
// may be columns depend on the source.
const chosenSpec = () => chosenSource().specs.find((s) => s.name === $('new-batch').elements.spec.value);
// The title of the workflow chosen, which is the title of a batch made
// without one.
const chosenTitle = () => $('new-batch').elements.spec.selectedOptions[0]?.textContent ?? '';
const fits = (choice, spec) => choice.name !== null && choice.specs.some((s) => s.name === spec);
// The label of the batch chosen for each batch that the source chosen reads,
// by the name of the read; null while one of them has no batch to read.
function chosenUpstream() {
  if (way() !== 'source') return {};
  const chosen = {};
  for (const select of $('new-reads').querySelectorAll('select')) {
    if (!select.value) return null;
    chosen[select.dataset.read] = select.value;
  }
  return chosen;
}
// `chosenUpstream()` as the query of api/sources/rows: NAME=LABEL each.
const upstreamQuery = () => Object.entries(chosenUpstream() ?? {}).map(([read, label]) => `${read}=${label}`);

// Lists the sources that fit the workflow chosen. The source a person chose
// stays if it fits. Otherwise the source is that of `preset` if it fits, else
// that of the batch shown if it fits, else the first that fits, else none;
// with `bare`, none. A source that stays keeps its range.
function chooseWorkflow(bare = false, preset = {}) {
  const {elements} = $('new-batch');
  const before = elements.source.value;
  const offered = choices.flatMap((c, i) => (fits(c, elements.spec.value) ? [String(i)] : []));
  elements.source.replaceChildren(
    ...offered.map((i) => h('option', {value: i, text: `from ${choices[i].name}`})),
    h('option', {value: FILE, text: 'from a table file'}),
    h('option', {value: none, text: 'none: no rows'}),
  );
  elements.title.placeholder = chosenTitle();
  drawFormUnmet();
  const kept = sourcePicked && [...offered, FILE, String(none)].includes(before);
  const named = (name) => offered.find((i) => choices[i].name === name);
  const first = named(preset.source) ?? named(view.state?.follow.row_source) ?? offered[0];
  elements.source.value = kept ? before : bare ? none : (first ?? none);
  sourcePicked = kept;
  if (elements.source.value === before && way() === 'source') chooseSpec();
  else chooseSource(preset.upstream);
}

// Shows the fields of the way chosen, and the columns of the workflow.
// `upstream` is passed on to `chooseUpstream`.
function chooseSource(upstream = {}) {
  const source = chosenSource();
  const kind = way();
  const {elements} = $('new-batch');
  const unfilled = choices.some((c) => fits(c, elements.spec.value)) ? '' : `No row source fits ${chosenTitle()}. `;
  $('new-rows').textContent = {
    none: `${unfilled}The batch starts without rows: add them, or load a table.`,
    [FILE]: 'The batch gets the rows and the columns of the file.',
    source: '',
  }[kind];
  $('new-range').hidden = kind !== 'source';
  $('new-follow').hidden = kind !== 'source';
  $('new-file').hidden = kind !== FILE;
  $('new-columns-field').hidden = kind === FILE;
  chooseUpstream(kind === 'source' ? source : null, upstream);
  chooseSpec();
  if (kind === 'source') loadSourceRows(source.name);
}

// A select per batch that `source` reads, labelled with the name of the
// read, of the batches it can read there: the batch of `upstream` for that
// read, else the batch shown, if it is one of them, else the first.
function chooseUpstream(source, upstream = {}) {
  const reads = Object.entries(source?.reads ?? {});
  $('new-reads').replaceChildren(
    ...reads.map(([name, read]) => {
      const offered = source.upstream[name];
      const select = h('select', {id: `new-upstream-${name}`, 'data-read': name}, ...offered.map((b) => h('option', {value: b.label, text: b.title})));
      const wanted = [upstream[name], view.state?.label].find((label) => offered.some((b) => b.label === label));
      if (wanted) select.value = wanted;
      select.onchange = () => loadSourceRows(source.name);
      const hint = offered.length ? `${capitalized(read)}.` : noUpstream(name, read);
      return h('div', {class: 'field'}, h('label', {for: select.id, text: `Reads ${name}`}), select, h('small', {text: hint}));
    }),
  );
}

const noUpstream = (name, read) => `This source reads ${read} as ${name}, and there is none. Make one first.`;

// What the source chosen reads and has no batch for, in words.
const missingUpstream = () =>
  Object.entries(chosenSource().reads)
    .filter(([name]) => !chosenSource().upstream[name].length)
    .map(([name, read]) => noUpstream(name, read))
    .join(' ');

// The text beside the Follow box.
function drawFollowChoice() {
  const others = (view.batchData?.rows ?? []).filter((batch) => batch.follows).map((batch) => batch.title);
  const ticked = $('new-batch').elements.follow.checked;
  const n = ticked && sourceRows ? sourceRows.rows.filter((row) => row.mark === 'taken').length : 0;
  const none = ticked && rangeChosen().later;
  $('new-follow-other').textContent = [
    n ? `${count(n)} taken ${n === 1 ? 'is' : 'are'} reduced at once.` : '',
    none ? 'The batch gets only the rows that arrive later.' : '',
    others.length ? `${others.join(', ')} ${others.length === 1 ? 'follows' : 'follow'}${ticked ? ' too' : ''}.` : '',
  ].join(' ').trim();
}

// The range chosen: its first and last keys, null where open. `later` means
// no row now: the batch gets only the rows added later.
function rangeChosen() {
  const {first, last} = $('new-batch').elements;
  const later = first.selectedOptions[0]?.hasAttribute('data-later') ?? false;
  return later ? {first: null, last: null, later} : {first: first.value || null, last: last.value || null, later};
}

// With Follow ticked, or a range of no row now, the range has no last row,
// and "to" is cleared and disabled. Returns whether "to" was cleared, so that
// the rows are marked again.
function chooseFollow() {
  const {follow, last} = $('new-batch').elements;
  const open = follow.checked || rangeChosen().later;
  const cleared = open && last.value !== '';
  if (open) last.value = '';
  last.disabled = open;
  if (last.options[0]) last.options[0].textContent = follow.checked ? 'open: Follow adds every later row' : open ? 'no row now' : 'the last';
  drawFollowChoice();
  return cleared;
}

// The parameter boxes of the workflow chosen. A parameter that the source
// fills is always a column. The others start as the columns of the batch
// shown if it is of that workflow, else without a source as the default
// columns of the workflow. Only a batch shown of that workflow offers its
// settings to start with.
function chooseSpec() {
  const {name, source_columns: sourceColumns} = chosenSource();
  const spec = chosenSpec();
  const batch = view.state;
  const alike = batch?.header.spec === spec?.name;
  const ticked = alike ? batch.columns.map((c) => c.name) : name === null ? (spec?.default_columns ?? []) : [];
  $('new-columns').replaceChildren(
    ...(spec?.params ?? []).map((p) => {
      const fixed = sourceColumns.includes(p.name);
      const box = h('input', {type: 'checkbox', name: 'column', value: p.name, checked: fixed || ticked.includes(p.name), disabled: fixed});
      return h('label', {title: fixed ? `Filled by ${name}` : null}, box, p.title);
    }),
  );
  $('new-settings').hidden = !alike;
  $('new-like').textContent = alike ? `Start with the settings of ${batch.title}` : '';
}

// Loads the rows of the source for the range. Only a complete row can be the
// first or the last. A source that reads batches has no rows until each has
// a batch chosen.
async function loadSourceRows(name) {
  const {elements} = $('new-batch');
  sourceRows = null;
  for (const end of [elements.first, elements.last]) end.replaceChildren();
  if (!chosenUpstream()) {
    $('new-source-rows').replaceChildren();
    return;
  }
  drawRange();
  const loaded = await markRange(name);
  if (!loaded) return;
  const complete = loaded.rows.filter((row) => row.mark !== 'incomplete');
  const option = (row) => h('option', {value: row.key, text: row.name === row.key ? row.key : `${row.name} (${row.key})`});
  elements.first.replaceChildren(
    h('option', {value: '', text: 'the first'}),
    ...complete.map(option),
    h('option', {value: '', 'data-later': true, text: 'no row now'}),
  );
  elements.last.replaceChildren(h('option', {value: '', text: 'the last'}), ...complete.map(option));
  chooseFollow();
}

// Fetches how the range chosen marks each row of the source, and draws it.
// If the server rejects the range, the error shows, and the rows show
// without marks.
async function markRange(name = chosenSource().name) {
  const {first, last, later} = rangeChosen();
  const upstream = upstreamQuery();
  const ends = {name, ...(first && {first}), ...(last && {last}), ...(later && {later}), upstream};
  const said = (text) => {
    $('new-rows').textContent = text;
    if (sourceRows) drawRange(false);
  };
  const loaded = await request(`sources/rows?${query(ends)}`, {kind: 'source-rows', say: said});
  if (!loaded || way() !== 'source' || chosenSource().name !== name || upstreamQuery().join('&') !== upstream.join('&')) return null;
  sourceRows = loaded;
  drawRange();
  return loaded;
}

function drawRange(marked = true) {
  const box = $('new-source-rows');
  if (!sourceRows) {
    $('new-rows').textContent = '';
    return box.replaceChildren(h('div', {class: 'empty', text: 'Listing the rows…'}));
  }
  box.replaceChildren(sourceTable(sourceRows, (row) => (marked ? row.mark : '')));
  if (!marked) return;
  const n = (mark) => sourceRows.rows.filter((row) => row.mark === mark).length;
  const incomplete = n('incomplete');
  const later = incomplete ? `; ${count(incomplete)} incomplete, which Follow adds once complete if the batch follows` : '';
  $('new-rows').textContent = `The batch gets ${count(n('taken'))}${later}.`;
  drawFollowChoice();
}

// A table of the rows of a source, with `status(row)` as a pill. With
// `picked`, each row gets a box, and each change calls `picked` with the
// keys checked.
function sourceTable({columns, rows: listed}, status, picked) {
  if (!listed.length) return h('div', {class: 'empty', text: 'No rows.'});
  const boxes = [];
  const pills = {incomplete: 'st-incomplete', taken: 'st-done'};
  const body = listed.map((row) => {
    const said = status(row);
    const box = picked && h('input', {type: 'checkbox', value: row.key, 'aria-label': row.name});
    if (box) {
      box.onchange = () => picked(boxes.filter((b) => b.checked).map((b) => b.value));
      boxes.push(box);
    }
    return h(
      'tr',
      {class: said === 'left out' ? 'out' : null},
      box && h('td', {}, box),
      h('td', {text: row.name}),
      columns.map((c) => h('td', {text: row.cells[c.name]})),
      h('td', {}, said && h('span', {class: `pill ${pills[said] ?? 'st-cancelled'}`, text: said})),
    );
  });
  const head = h('tr', {}, picked && h('th'), h('th', {text: 'Name'}), columns.map((c) => h('th', {text: c.title})), h('th'));
  return h('table', {}, h('thead', {}, head), h('tbody', {}, body));
}

// Posts the form, one request at a time, through the queue, so that the batch
// starts with the settings of an Apply sent before.
async function makeBatch(event) {
  event.preventDefault();
  const form = $('new-batch');
  const button = form.querySelector('[type=submit]');
  if (button.disabled) return;
  const {elements} = form;
  const say = (text) => ($('new-problem').textContent = text);
  const {title, description} = headerOf(form);
  const header = {
    title: title || chosenTitle(),
    description,
    spec: chosenSpec()?.name ?? '',
    ...(!$('new-settings').hidden && elements.like.checked && {settings_from: view.state.label}),
  };
  const [file] = elements.table.files;
  if (way() === FILE && !file) return say('Choose a table file.');
  if (!chosenUpstream()) return say(missingUpstream());
  button.disabled = true;
  const [url, body] = way() === FILE
    ? [`batches/table?${query({...header, name: file.name})}`, file]
    : [
        'batches',
        {
          ...header,
          source: chosenSource().name,
          upstream: chosenUpstream(),
          ...rangeChosen(),
          parameter_columns: [...form.querySelectorAll('[name=column]:checked')].map((box) => box.value),
          follow: way() === 'source' && elements.follow.checked,
        },
      ];
  const page = here;
  const made = await queued(() => request(url, {body, say, page}));
  // The form's own entry of the history gives way to the new batch, so that
  // Back returns to the rows left.
  if (made) show(batchUrl(made.label), 'rows', newBatchEntry ? 'replaceState' : 'pushState');
  else button.disabled = false;
}

// A dialog of rows of the source, as the API at `listed` lists them, whose
// button `verb` posts the keys checked to the action `url`. `none` is what
// the dialog shows if the list is empty.
async function openSourceRows(id, listed, url, verb, none) {
  const shown = await request(listed, {kind: listed});
  if (!shown) return;
  const dialog = $(id);
  const button = dialog.querySelector('.primary');
  let keys = [];
  const picked = (chosen) => {
    keys = chosen;
    button.disabled = keys.length === 0;
    button.textContent = keys.length ? `${verb} ${count(keys.length)}` : verb;
  };
  picked([]);
  dialog.querySelector('.source-rows').replaceChildren(
    shown.rows.length ? sourceTable(shown, (row) => row.mark, picked) : h('div', {class: 'empty', text: none}),
  );
  dialog.returnValue = '';
  dialog.onclose = () => dialog.returnValue === button.value && act(url, {keys});
  dialog.showModal();
}

// The dialog "Add rows from the source": the rows of the source that the batch
// lacks.
const openAddRows = () =>
  openSourceRows('add-rows', 'rows/available', 'rows/add', 'Add', 'Every row of the source is in the batch.');

// The dialog "Replace rows from the source": the rows of the batch that the
// source now makes otherwise, with the columns changed.
const openReplaceRows = () =>
  openSourceRows('replace-rows', 'rows/changed', 'rows/replace', 'Replace', 'The source makes each row of the batch as it is.');

// "Make this a setting" in the header menu of a column. If the rows differ,
// the person chooses a value, which is sent as the key of a row that holds it.
async function makeSetting(column) {
  const values = await request(`columns/values?${query({name: column.name})}`, {kind: 'values'});
  if (!values) return;
  if (values.length < 2) return act('columns/setting', {name: column.name});
  const dialog = $('make-setting');
  dialog.querySelector('h3').textContent = `Make ${column.title} a setting`;
  const empty = column.default_full_text ? `empty: the default, ${column.default_full_text}` : 'empty';
  $('setting-values').replaceChildren(
    ...values.map(({key, text}, i) =>
      h('label', {}, h('input', {type: 'radio', name: 'value', value: key, checked: i === 0}), text || empty),
    ),
  );
  dialog.returnValue = '';
  dialog.onclose = () => {
    if (dialog.returnValue !== 'make') return;
    act('columns/setting', {name: column.name, key: dialog.querySelector('[name=value]:checked').value});
  };
  dialog.showModal();
}

// The verb of the primary button, as a running action shows it.
const VERBING = {Reduce: 'Reducing', Export: 'Exporting'};

// The verb of the primary button of the batch shown as the page says that a
// row went through it: "reduced" or "exported".
const verbed = () => ({Reduce: 'reduced', Export: 'exported'})[view.state.action.verb];

// The reduce button, its menu, and the badges of the Settings tab.
function renderAction(action, settingsChanged) {
  const button = $('reduce');
  const running = action.progress !== null;
  const [finished, started] = action.progress ?? [0, 0];
  button.querySelector('.label').textContent = running
    ? `${VERBING[action.verb]}: ${finished} of ${started} done`
    : action.label;
  document.querySelectorAll('.verb').forEach((word) => (word.textContent = action.verb));
  button.querySelector('.bar').style.width = running ? `${(100 * finished) / started}%` : '0';
  button.classList.toggle('running', running);
  button.disabled = running || action.remaining === 0 || Boolean(action.blocked);
  button.title = action.blocked ? `${action.blocked}. See the Settings tab.` : '';
  $('cancel').hidden = action.running === 0;
  $('n-remaining').textContent = action.remaining;
  $('n-again').textContent = action.again;
  $('n-settings-changed').textContent = settingsChanged;
  const counted = {remaining: action.remaining, 'settings changed': settingsChanged, all: action.again};
  for (const [which, n] of Object.entries(counted)) {
    document.querySelector(`[data-reduce="${which}"]`).disabled = Boolean(action.blocked) || n === 0;
  }
  $('reduce-more').disabled = Boolean(action.blocked);
  for (const id of ['reduce-more', 'reduce-settings-changed']) $(id).title = action.blocked ?? '';
  $('settings-badge').hidden = !action.blocked;
  $('settings-badge').title = action.blocked ?? '';
  $('settings-changed-badge').hidden = settingsChanged === 0;
  $('settings-changed-badge').textContent = settingsChanged;
  $('settings-changed-badge').title = `${count(settingsChanged)} with changed settings`;
}

const CHIPS = ['all', 'ready', 'running', 'done', 'settings changed', 'outdated', 'failed', 'incomplete', 'cancelled', 'cleared'];

// The chip of each status is made once and updated in place, so that a chip
// with the keyboard focus does not lose it.
const chips = new Map();

function chip(status) {
  if (!chips.has(status)) {
    chips.set(
      status,
      h(
        'button',
        {
          type: 'button',
          class: `chip ${statusClass(status)}`,
          onclick: () => {
            view.filter = view.filter === status ? 'all' : status;
            remember();
            rows.filter(view.filter);
            renderChips(view.state.counts);
          },
        },
        h('span', {class: 'dot'}),
        h('span', {text: status}),
        h('span', {class: 'n'}),
      ),
    );
  }
  return chips.get(status);
}

function renderChips(counts) {
  const box = $('chips');
  const shown = CHIPS.filter((s) => s === 'all' || counts[s] > 0 || s === view.filter);
  shown.forEach((status, i) => {
    const element = chip(status);
    element.setAttribute('aria-pressed', String(view.filter === status));
    element.querySelector('.n').textContent = counts[status];
    if (box.children[i] !== element) box.insertBefore(element, box.children[i] ?? null);
  });
  [...box.children].slice(shown.length).forEach((element) => element.remove());
}

// Shows why nothing was reduced, until the message is closed or the errors
// change.
function renderSubmitErrors(errors) {
  const key = JSON.stringify(errors);
  if (!errors.length) {
    if (shownMessage) hideMessage();
    return;
  }
  if (key === view.dismissed || key === shownMessage) return;
  showMessage(`Nothing was ${verbed()}.`, errors.map((e) => e.text), key);
}

function renderFollow(follow) {
  placeAddRow(follow.row_source !== null);
  $('follow').hidden = follow.row_source === null || follow.on;
  $('follow-status').hidden = $('stop-follow').hidden = !follow.on;
  const status = $('follow-status');
  status.classList.toggle('bad', Boolean(follow.failure));
  const incomplete = follow.incomplete ? `; ${count(follow.incomplete)} of the source incomplete` : '';
  status.textContent = follow.failure ?? `Following, every ${follow.interval} s${incomplete}`;
  status.title = status.textContent;
  rows.empty.textContent = follow.on ? 'No rows yet. Follow adds the rows of the runs that arrive.' : NO_ROWS;
}

// With a row source, the footer adds rows by the menu "Add rows", whose first
// item is the button "Add row"; without one, that button stands alone.
function placeAddRow(inMenu) {
  const [button, menu] = [$('add-row'), $('add-menu')];
  if (menu.contains(button) !== inMenu) {
    if (inMenu) menu.querySelector('.menu-items').prepend(button);
    else menu.before(button);
    button.textContent = inMenu ? 'Empty row…' : '+ Add row';
    button.classList.toggle('quiet', !inMenu);
  }
  showAddRow();
}

// The button or the menu that adds rows shows unless the form of the key does.
function showAddRow() {
  const inMenu = $('add-menu').contains($('add-row'));
  const closed = $('add-form').hidden;
  $('add-row').hidden = !inMenu && !closed;
  $('add-menu').hidden = !inMenu || !closed;
}

function startFollowing() {
  const {title, follow} = view.state;
  const done = exportMethodOf(view.state) === 'catalogue'
    ? `its rows not exported yet and the rows that arrive are exported to SciCat. ${NOT_REMOVED}`
    : `its rows not ${verbed()} yet are ${verbed()}.`;
  const question = `Follow? Every ${follow.interval} s, the rows of the source that arrive are added to "${title}", and ${done}`;
  if (confirm(question)) act('follow');
}

const NOT_REMOVED = 'A dataset cannot be removed from this page.';

// Whether to go on with an action that reduces `n` rows: always, except on an
// export batch to SciCat, which asks first, since a dataset stays.
const confirmedUpload = (n) => exportMethodOf(view.state) !== 'catalogue' || confirm(`Export ${count(n)} to SciCat? ${NOT_REMOVED}`);

function stopFollowing() {
  const question = `Stop following? Rows that arrive later are then added to "${view.state.title}" only when it follows again, or with "Add rows from the source".`;
  if (confirm(question)) act('follow/stop');
}

// Apply and Discard are never disabled, since a click on them may first send
// a typed value, at the blur.
function renderSettings(state) {
  const {action, settings_unapplied: changed, settings_problem: problem} = state;
  // A row that runs once is not counted: it is not reduced again.
  $('settings-changed').hidden = action.settings_changed === 0;
  $('settings-changed-state').textContent = `${count(action.settings_changed)} with changed settings.`;
  $('reduce-settings-changed').disabled = Boolean(action.blocked);
  renderDraft($('draft'), changed, problem ? `${problem}.` : '');
  // The file holds the settings in force, so it waits for Apply or Discard.
  const download = document.querySelector('[data-file="settings.yaml"]');
  download.disabled = changed;
  download.title = changed ? `${action.blocked} first.` : '';
  const offer = (node) =>
    node.column
      ? h(
          'span',
          {class: 'column-note'},
          h('span', {class: 'hint', text: 'A column: a row may give its own', title: 'Each row whose cell is empty takes this value, also a row added later.'}),
          h('button', {
            type: 'button',
            class: 'quiet small',
            text: 'Default',
            title: 'Back to the default of the parameter, or to no setting if it has none: then a row whose cell is empty is incomplete.',
            onclick: () => act('settings', {path: node.path, op: 'reset'}),
          }),
        )
      : state.may_be_columns.includes(node.path[0]) &&
        h('button', {
          type: 'button',
          class: 'quiet small',
          text: 'Make this a column',
          title: 'Each row may then give its own value in its cell. A row whose cell is empty, also one added later, takes this setting.',
          onclick: () => act('settings/column', {name: node.path[0]}),
        });
  renderForm($('settings'), state.settings, (edit) => act('settings', edit), offer);
}

// The tab "Batch". The inputs are filled again only when the header changes,
// so that a typed value stays while the page polls.
function renderBatch(state) {
  const {header, label} = state;
  const from = rowsFrom(state.batches.find((b) => b.label === label), state.batches);
  const fixed = {
    Workflow: [header.workflow],
    'Rows from': from,
    Columns: [state.columns.map((c) => c.title).join(', ')],
    Label: [label],
  };
  const shownFixed = Object.entries(fixed).filter(([, nodes]) => nodes.length > 0);
  $('batch-fixed').replaceChildren(...shownFixed.flatMap(([name, nodes]) => [h('dt', {text: name}), h('dd', {}, ...nodes)]));
  const form = $('batch-form');
  const shown = JSON.stringify([state.title, header]);
  if (shown === form.shown) return;
  form.shown = shown;
  form.elements.title.value = state.title;
  form.elements.description.value = header.description;
}

// What the tab "Batch" says of the outputs of the batch shown: an export
// batch offers no "Clear outputs", since its outputs are what it exported.
function renderOutputsOf(state) {
  const method = exportMethodOf(state);
  $('clear-batch').hidden = Boolean(method);
  $('remove-clear-choice').hidden = Boolean(method);
  $('clear-hint').textContent = method ? `Its outputs are not cleared: ${KEPT[method]}.` : 'Deletes the outputs of every row, to free disk space. The rows stay.';
  $('remove-hint').textContent = method ? REMOVED[method] : 'The results of the batch stay in the workspace, unless you clear them too.';
}

// The export method of the batch shown; none if it is no export batch.
const exportMethodOf = (state) => state.batches.find((b) => b.label === state.label)?.export;

// Why the outputs of an export batch are not cleared, by its method.
const KEPT = {
  files: 'they are the files it exported; removing the batch deletes them',
  catalogue: 'they are the datasets it exported, which stay in SciCat',
};

// What removing an export batch does to what it exported, by its method.
const REMOVED = {
  files: 'The files it exported are deleted.',
  catalogue: 'The datasets it exported stay in SciCat.',
};

function saveBatch(event) {
  event.preventDefault();
  const say = (text) => ($('batch-problem').textContent = text);
  say('');
  act('batch', headerOf($('batch-form')), say);
}

// Removes this batch, and its outputs if ticked, then shows in its place in
// the history the batch it read if it is an export batch, else the root.
async function removeBatch() {
  const {state} = view;
  const method = exportMethodOf(state);
  const clear = !method && $('remove-clear').checked;
  const results = method
    ? REMOVED[method]
    : clear
      ? `Its outputs are deleted too. ${REDUCED_AGAIN}`
      : 'Its results stay in the workspace.';
  const question = `Remove the batch "${state.title}"? Its title, description, settings and table are removed. ${results}`;
  if (!confirm(question)) return;
  const read = method && Object.values(state.batches.find((b) => b.label === state.label).upstream)[0];
  const next = read && state.batches.some((b) => b.label === read) ? batchUrl(read) : root();
  const [page, at] = [here, changes];
  const done = await queued(() => request('batch/remove', {body: {clear}, page}));
  if (!done || at !== changes) return;
  await show(next, null, 'replaceState');
  toast(done.notice);
}

const REDUCED_AGAIN = 'The records stay, and a reduction of the same rows computes the outputs again. Rows of other batches that read these outputs must then be pointed to the new results.';

// Clears the outputs of the rows `keys`, or of the whole batch if none.
function clearOutputs(keys) {
  const what = keys.length ? `the ${count(keys.length)} selected` : `the batch "${view.state.title}"`;
  if (confirm(`Clear the outputs of ${what}, to free disk space? ${REDUCED_AGAIN}`)) act('clear', {keys});
}

// Clears the outputs of every batch of the workspace, an action of the
// workspace. The page of a batch then refreshes its state.
function clearAll() {
  if (!confirm(`Clear the outputs of every batch, removed ones too, to free disk space? The outputs of an export batch stay, since they are what it exported. ${REDUCED_AGAIN}`)) return;
  queued(async () => {
    const done = await request('outputs/clear', {body: {}});
    if (!done) return;
    toast(done.notice);
    if (view.state) await refresh().catch(() => {});
  });
}

function replaceChanges() {
  return !view.state.settings_unapplied || confirm('The settings form holds changes that are not applied. Replace them?');
}

function selectedRows() {
  return view.state.rows.filter((row) => view.selected.includes(row.key));
}

function renderSelection() {
  const n = view.selected.length;
  $('selection').textContent = n ? `${n} selected` : '';
  $('remove').hidden = n === 0;
  $('clear').hidden = n === 0 || Boolean(exportMethodOf(view.state));
  $('n-selected').textContent = n;
  document.querySelector('[data-reduce="selected"]').disabled = n === 0 || Boolean(view.state.action.blocked);
  renderResultFiles();
  renderPlot();
}

// The entries "Download results as ..." of the menu Files, one per format:
// the results of the rows selected, else of all rows.
function renderResultFiles() {
  const rows = view.selected.length ? selectedRows() : view.state.rows;
  const done = rows.filter((row) => row.result);
  const old = done.filter((row) => row.result === 'outdated').length;
  const which = view.selected.length ? 'selected' : 'all';
  const said = `${done.length} ${which}${old ? `, ${old} outdated` : ''}`;
  const formats = view.state.downloads;
  $('results-heading').hidden = !formats.length;
  $('results-downloads').replaceChildren(
    ...formats.map((format) =>
      h(
        'button',
        {
          type: 'button',
          'data-format': format.name,
          title: format.description,
          disabled: done.length === 0,
          onclick: () => {
            $('files').querySelector('.menu-items').hidden = true;
            downloadResults(rows, format.name);
          },
        },
        `Download results as ${format.title} `,
        h('small', {text: said}),
      ),
    ),
  );
}

// The bar above the Settings: whether the form holds a change not applied,
// and `said`, such as why the form is invalid.
function renderDraft(bar, changed, said) {
  bar.classList.toggle('changed', changed);
  bar.querySelector('.settings-bar-state').textContent = changed ? `Changed, not applied yet. ${said}`.trim() : said || 'No change to apply.';
}

// The result

const PLOT_LAYOUT = {
  margin: {l: 64, r: 12, t: 8, b: 44},
  paper_bgcolor: 'rgba(0,0,0,0)',
  plot_bgcolor: 'rgba(0,0,0,0)',
  font: {family: 'system-ui, -apple-system, "Segoe UI", sans-serif', size: 12, color: '#2b2f36'},
  hovermode: 'closest',
  hoverlabel: {font: {size: 12}},
};
const AXIS = {gridcolor: '#eceef1', linecolor: '#8a919c', zeroline: false, tickfont: {size: 11}};
const PLOT_CONFIG = {
  displaylogo: false,
  responsive: true,
  modeBarButtons: [['zoom2d', 'pan2d', 'resetScale2d', 'toImage']],
};

// An axis of a figure in the style of the page, on `scale`. The figure's own
// scale keeps its ticks; another scale drops the ticks set for that one.
function axis(given, scale) {
  if (scale === given.type) return {...given, ...AXIS};
  const {dtick, minor, ...rest} = given;
  return {...rest, ...AXIS, type: scale, exponentformat: scale === 'log' ? 'power' : 'e'};
}

// The title of the view of the results shown: the one chosen, if the
// batch's spec still has it, else the first; null if the spec has no view.
function shownView() {
  const views = view.state.views;
  return views.includes(view.resultView) ? view.resultView : (views[0] ?? null);
}

// The choice of the view of the results, if the spec has more than one.
function renderViewChoice() {
  const choice = $('plot-view');
  const views = view.state.views;
  choice.hidden = views.length < 2;
  if (choice.dataset.views !== JSON.stringify(views)) {
    choice.replaceChildren(...views.map((title) => h('option', {value: title, text: title})));
    choice.dataset.views = JSON.stringify(views);
  }
  choice.value = shownView() ?? '';
}

// The Plotly plots of the figures shown, in order.
const plots = () => [...$('plot').querySelectorAll('.figure-plot')];

// Plotly fits a plot to its box only when the window changes size; the box
// also changes with the legend below and with the number of plots beside it.
const resizes = new ResizeObserver((entries) => {
  if ($('plot').hidden) return;
  for (const {target} of entries) if (target.data) Plotly.Plots.resize(target);
});

// A plot per figure in the grid #plot, each under a title: the figure's label,
// if it has one. Plots that stay are redrawn with Plotly.react, which keeps
// their zoom while `uirevision` does not change.
function drawFigures(figures, layoutOf) {
  const grid = $('plot');
  while (grid.children.length > figures.length) {
    const plot = grid.lastElementChild.querySelector('.figure-plot');
    resizes.unobserve(plot);
    Plotly.purge(plot);
    grid.lastElementChild.remove();
  }
  while (grid.children.length < figures.length) {
    const plot = h('div', {class: 'figure-plot'});
    grid.append(h('div', {class: 'figure'}, h('div', {class: 'figure-title'}), plot));
    resizes.observe(plot);
  }
  figures.forEach((figure, i) => {
    const [title, plot] = grid.children[i].children;
    title.textContent = figure.layout.meta?.label ?? '';
    title.hidden = !title.textContent;
    Plotly.react(plot, figure.data, layoutOf(figure), PLOT_CONFIG);
  });
}

async function renderPlot() {
  renderViewChoice();
  const chosen = view.selected.length ? selectedRows() : view.state.rows;
  const drawn = chosen.filter((row) => row.result).map((row) => [row.key, row.record, row.result, row.name]);
  const shown = shownView();
  const what = JSON.stringify([view.selected, drawn, view.scales[shown], view.zoom, shown]);
  renderLegend();
  if (what === view.plotted) return;
  view.plotted = what;
  const answer = await request('plot', {body: {keys: view.selected, view: shown}, kind: 'plot'});
  if (!answer) return;
  const {figures, note, kind, colors, row, outputs} = answer;
  const [first] = figures;
  // An image keeps its axes: the toggles of the scales are of curves.
  const curves = !['Image', 'Images'].includes(kind);
  // The outputs of a row name it in the title, not in a legend.
  view.legend = {colors, row: outputs.length ? null : row};
  renderLegend();
  const quantity = first?.layout?.meta?.quantity ?? 'Result';
  const n = view.selected.length;
  const one = view.state.rows.find((r) => r.key === row);
  $('plot-title').textContent = one
    ? `${quantity} of ${one.name}`
    : n
      ? `${quantity} of the ${count(n)} selected`
      : `${quantity} of the rows done`;
  if (!first) $('plot-title').textContent = one && outputs.length ? one.name : 'Results';
  renderOutputs(outputs);
  document.querySelector('.axes').hidden = !first || !curves;
  $('plot-note').textContent = first ? note : '';
  $('plot-empty').hidden = Boolean(first) || outputs.length > 0;
  $('plot').hidden = !first;
  if (!first) {
    $('plot-empty').textContent = note;
    return;
  }
  // The scale of an axis of a figure: the one a person chose for this view,
  // else the figure's, which the view's author set. An image has no toggles.
  const scale = (figure, name) => view.scales[shown]?.[name] ?? figure.layout[`${name}axis`].type;
  document.querySelectorAll('[data-axis]').forEach((button) => {
    button.setAttribute('aria-pressed', String(scale(first, button.dataset.axis) === 'log'));
  });
  drawFigures(figures, (figure) => ({
    ...figure.layout,
    ...PLOT_LAYOUT,
    showlegend: false,
    uirevision: view.zoom,
    xaxis: axis(figure.layout.xaxis, scale(figure, 'x')),
    yaxis: axis(figure.layout.yaxis, scale(figure, 'y')),
  }));
}

// The outputs of one row of a spec without a view, such as the files that an
// export wrote: a term per output, a line per item of a list.
function renderOutputs(outputs) {
  const list = $('plot-outputs');
  list.hidden = !outputs.length;
  list.replaceChildren(
    ...outputs.flatMap(([title, text]) => [
      h('dt', {text: title}),
      h('dd', {}, ...text.split('\n').map((line) => h('div', {text: line}))),
    ]),
  );
}

// The legend. For a view that draws a curve per row: a line per row, with the
// colour of its curve, dashed if outdated, and its status unless done. For a
// view that draws one row: that row with its status, then a line per label
// with the colour of its curve, or of its marker on the images. Above it, a
// count per status, with the reason if all its rows share it. For `settings
// changed`, that is the settings that changed, since the full reason is long.
function renderLegend() {
  const {colors, row: one} = view.legend;
  const shown = one !== null
    ? view.state.rows.filter((row) => row.key === one)
    : view.selected.length
      ? selectedRows()
      : view.state.rows.filter((row) => row.key in colors);
  const groups = Map.groupBy(shown.filter((row) => row.status !== 'done'), (row) => row.status);
  $('legend-summary').replaceChildren(
    ...[...groups].map(([status, group]) => {
      const reasons = new Set(group.map((row) => (status === 'settings changed' ? row.changed : row.reason)));
      const [reason] = reasons;
      const text = reasons.size === 1 && reason ? `${group.length} ${status}: ${reason}` : `${group.length} ${status}`;
      return h('span', {text});
    }),
  );
  const swatch = (color, dashed) =>
    h('span', {class: `swatch${color ? (dashed ? ' dashed' : '') : ' none'}`, style: color ? `--color: ${color}` : null});
  const outdated = (row) => row.result === 'outdated';
  $('legend').replaceChildren(
    ...shown.map((row) =>
      h(
        'li',
        {title: [row.name, row.reason].filter(Boolean).join(': ')},
        one === null && swatch(colors[row.key], outdated(row)),
        h('span', {class: 'name', text: row.name}),
        row.status !== 'done' && h('span', {class: `pill ${statusClass(row.status)}`, text: row.status}),
      ),
    ),
    ...(one === null || !shown.length
      ? []
      : Object.entries(colors).map(([label, color]) =>
          h('li', {title: label}, swatch(color, outdated(shown[0])), h('span', {class: 'name', text: label})),
        )),
  );
}

// One row

async function loadRow() {
  const pane = $('tab-row');
  const row = view.selected.length === 1 && view.state.rows.find((r) => r.key === view.selected[0]);
  if (!row) {
    view.detail = '';
    const text = view.selected.length > 1
      ? 'Select only one row to see its details.'
      : `Select a row to see what it was ${verbed()} with, or why it failed.`;
    pane.replaceChildren(h('div', {class: 'empty', text}));
    return;
  }
  const only = () => view.selected.length === 1 && view.selected[0] === row.key;
  const detail = await request(`row?${query({key: row.key})}`, {kind: 'row', fresh: only});
  if (detail) renderRow(detail);
}

function renderRow(detail) {
  const row = view.state.rows.find((r) => r.key === detail.key);
  if (!row) return;
  const json = JSON.stringify([detail, row, view.state.columns]);
  if (json === view.detail) return;
  view.detail = json;
  const tried = row.status === 'failed' || row.status === 'cancelled';
  const reasonClass = {failed: 'bad', cancelled: 'bad', incomplete: 'warn', outdated: 'info', 'settings changed': 'settings-changed'}[row.status];
  const useSettings = () => replaceChanges() && act('row/use-settings', {key: row.key}).then((done) => done && showTab('settings'));
  const settingsNames = Object.fromEntries([...view.state.columns.map((c) => [c.name, c.title]), ...view.state.settings.map((n) => [n.path[0], n.label])]);
  const parts = [
    h('div', {class: 'row-head'}, h('h2', {text: row.name}), h('span', {class: `pill ${statusClass(row.status)}`, text: row.status})),
    h(
      'dl',
      {class: 'summary'},
      view.state.columns.map((c) => {
        const {text, full_text, outputs} = row.cells[c.name];
        const title = full_text || c.default_full_text || null;
        return [h('dt', {text: c.title}), h('dd', {text: text || c.default || '—', title}, outputs.length > 0 && h('small', {class: 'outputs', text: outputs.join(', ')}))];
      }),
    ),
    row.reason && h('div', {class: `reason ${reasonClass ?? ''}`, text: row.reason}),
    row.newer && h('div', {class: 'reason newer', text: `${capitalized(row.newer)}.`}),
    detail.reduced_with
      ? h(
          'section',
          {class: 'reduced-with'},
          h('h3', {text: `${tried ? 'Tried' : capitalized(verbed())} on ${when(detail.created)} with`}),
          detail.differs.length > 0 &&
            h('p', {class: 'hint differs', text: `Differs from what the row takes now in ${detail.differs.map((n) => settingsNames[n] ?? n).join(', ')}.`}),
          summary(detail.reduced_with, detail.differs),
          detail.differs.length > 0 &&
            h('button', {type: 'button', text: 'Put these settings in the form', onclick: useSettings}),
        )
      : !row.record && h('p', {class: 'hint', text: `Not ${verbed()} yet.`}),
  ];
  const pane = $('tab-row');
  const focused = pane.contains(document.activeElement) && document.activeElement.textContent;
  pane.replaceChildren(...parts.filter(Boolean));
  // The buttons are rebuilt; the focus returns to the one with the same text.
  if (focused) [...pane.querySelectorAll('button')].find((b) => b.textContent === focused)?.focus();
}

// A time as 2026-11-10 13:11, in the time zone of the browser.
function when(iso) {
  const t = new Date(iso);
  const two = (n) => String(n).padStart(2, '0');
  return `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())} ${two(t.getHours())}:${two(t.getMinutes())}`;
}

// Wiring

function closeAdd() {
  $('add-form').hidden = true;
  showAddRow();
}

function openMenu(menu) {
  const items = menu.querySelector('.menu-items');
  const open = items.hidden;
  document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
  items.hidden = !open;
}

// Shows the view `page`. A `chosen` view becomes `view.page` and is stored,
// also in the entry of the history, for Back and Forward. The Batches view is
// of the workspace and uses the full width; the right pane and the Files menu
// are of the batch and show with its rows.
function showPage(page, chosen = true) {
  if (chosen) {
    view.page = page;
    remember();
    history.replaceState({page}, '');
  }
  document.querySelectorAll('[data-view]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === page)));
  $('view-rows').hidden = page !== 'rows';
  $('view-batches').hidden = page !== 'batches';
  document.querySelector('main').classList.toggle('wide', page !== 'rows');
  $('files').hidden = page !== 'rows';
  if (page === 'batches') countBatches();
  else rows?.built.then(() => rows.table.redraw());
  renderNetwork();
}

const TABS = ['settings', 'result', 'row', 'batch'];

function showTab(name) {
  // A stored tab that the page does not have shows Result.
  const tab = TABS.includes(name) ? name : 'result';
  view.tab = tab;
  remember();
  document.querySelectorAll('[data-tab]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
  for (const pane of TABS) $(`tab-${pane}`).hidden = pane !== tab;
  if (tab === 'row' && view.state) loadRow();
  if (tab === 'result' && !$('plot').hidden) plots().forEach((plot) => Plotly.Plots.resize(plot));
}

// No upload to SciCat is asked for here: a row of a catalogue export is final
// once exported, and one that is not final refers to another result, which
// is a change of a column, so it has status outdated.
function reduceSettingsChanged() {
  const n = view.state.action.settings_changed;
  const question = `${view.state.action.verb} the ${count(n)} with changed settings again, with the settings now?`;
  if (confirm(question)) act('reduce', {which: 'settings changed'});
}

// The number of rows that each entry of the menu of the primary button reduces.
function toReduce(which) {
  const {action} = view.state;
  return {remaining: action.remaining, all: action.again, selected: view.selected.length}[which];
}

function wire() {
  $('reduce').onclick = () => confirmedUpload(view.state.action.remaining) && act('reduce', {which: 'remaining'});
  $('reduce-more').onclick = () => openMenu($('reduce-split'));
  document.querySelectorAll('[data-reduce]').forEach((item) => {
    item.onclick = () => {
      $('reduce-split').querySelector('.menu-items').hidden = true;
      const which = item.dataset.reduce;
      if (which === 'settings changed') reduceSettingsChanged();
      else if (confirmedUpload(toReduce(which))) act('reduce', {which, keys: view.selected});
    };
  });
  $('cancel').onclick = () => act('cancel');
  $('follow').onclick = startFollowing;
  $('stop-follow').onclick = stopFollowing;
  $('settings-apply').onclick = () => act('settings/apply');
  $('settings-discard').onclick = () => act('settings/discard');
  $('reduce-settings-changed').onclick = reduceSettingsChanged;
  $('relist').onclick = () => act('relist');
  const newBatch = $('new-batch');
  $('new-problem').before(...headerFields('new'));
  newBatch.elements.title.title = 'A batch made without a title has the title of its workflow.';
  $('batch-form').querySelector('h3').after(...headerFields('batch'));
  $('new-batch-open').onclick = () => openNewBatch();
  newBatch.onsubmit = makeBatch;
  newBatch.elements.spec.onchange = () => chooseWorkflow();
  newBatch.elements.source.onchange = () => {
    sourcePicked = true;
    chooseSource();
  };
  newBatch.elements.first.onchange = () => {
    chooseFollow();
    markRange();
  };
  newBatch.elements.last.onchange = () => markRange();
  newBatch.elements.follow.onchange = () => chooseFollow() && markRange();
  $('add-rows-open').onclick = openAddRows;
  $('replace-rows-open').onclick = openReplaceRows;
  newBatch.querySelector('[data-cancel]').onclick = cancelNewBatch;
  newBatch.addEventListener('keydown', (event) => event.key === 'Escape' && cancelNewBatch());
  $('batch-form').onsubmit = saveBatch;
  $('remove-batch').onclick = removeBatch;
  $('remove').onclick = () => act('rows/remove', {keys: view.selected});
  $('clear').onclick = () => clearOutputs(view.selected);
  $('clear-batch').onclick = () => clearOutputs([]);
  $('clear-all').onclick = clearAll;
  document.querySelector('#message .close').onclick = () => {
    view.dismissed = shownMessage;
    hideMessage();
  };

  const addMenu = $('add-menu');
  addMenu.querySelector('.menu-button').onclick = () => openMenu(addMenu);
  addMenu.querySelector('.menu-items').addEventListener('click', () => (addMenu.querySelector('.menu-items').hidden = true));
  const addForm = $('add-form');
  $('add-row').onclick = () => {
    addForm.hidden = false;
    showAddRow();
    addForm.key.value = '';
    addForm.key.focus();
  };
  addForm.onsubmit = (event) => {
    event.preventDefault();
    const key = addForm.key.value.trim();
    act('rows/add-empty', {key}).then((done) => done && rows.reveal(key));
    closeAdd();
  };
  addForm.querySelector('[data-cancel]').onclick = closeAdd;
  addForm.key.addEventListener('keydown', (event) => event.key === 'Escape' && closeAdd());

  document.querySelectorAll('[data-view]').forEach((button) => (button.onclick = () => showPage(button.dataset.view)));
  document.querySelectorAll('[data-tab]').forEach((button) => (button.onclick = () => showTab(button.dataset.tab)));
  $('plot-view').onchange = (event) => {
    view.resultView = event.target.value;
    view.zoom += 1;
    remember();
    renderPlot();
  };
  // A toggle sets the scale of its axis, for the view shown, to the other of
  // the scale it shows.
  document.querySelectorAll('[data-axis]').forEach((button) => {
    button.onclick = () => {
      const shown = shownView();
      const scale = button.getAttribute('aria-pressed') === 'true' ? 'linear' : 'log';
      (view.scales[shown] ??= {})[button.dataset.axis] = scale;
      button.setAttribute('aria-pressed', String(scale === 'log'));
      view.zoom += 1;
      remember();
      renderPlot();
    };
  });

  const files = $('files');
  files.querySelector('.menu-button').onclick = () => openMenu(files);
  const loadTable = () => {
    const question = 'Load a table file? It replaces the table of this batch: its rows and its columns.';
    if (confirm(question)) $('pick-table').click();
  };
  const actions = {
    'load-table': loadTable,
    'load-settings': () => replaceChanges() && $('pick-settings').click(),
    'table.csv': () => download('table.csv', 'table.csv'),
    'table.xlsx': () => download('table.xlsx', 'table.xlsx'),
    'settings.yaml': () => download('settings.yaml', 'settings.yaml'),
  };
  files.querySelectorAll('[data-file]').forEach((item) => {
    item.onclick = () => {
      files.querySelector('.menu-items').hidden = true;
      actions[item.dataset.file]();
    };
  });
  for (const [input, url] of [[$('pick-table'), 'table'], [$('pick-settings'), 'settings.yaml']]) {
    input.onchange = async () => {
      if (!input.files.length) return;
      const file = input.files[0];
      input.value = '';
      const done = await act(`${url}?${query({name: file.name})}`, file);
      if (done && url === 'settings.yaml') showTab('settings');
    };
  }

  document.addEventListener('click', (event) => {
    if (!event.target.closest('.menu, .split')) {
      document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
    }
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    // Escape closes an open menu, else the expanded network.
    const menus = [...document.querySelectorAll('.menu-items:not([hidden])')];
    menus.forEach((m) => (m.hidden = true));
    if (!menus.length && view.expanded) expand(false);
  });
  // A press outside the header collapses the expanded network.
  document.addEventListener('pointerdown', (event) => {
    if (view.expanded && !event.target.closest('header.top')) expand(false);
  });
  // A narrower window may move the pill of the batch shown out of view.
  let width = innerWidth;
  window.addEventListener('resize', () => {
    if (innerWidth < width) revealShown();
    width = innerWidth;
  });
  window.addEventListener('popstate', (event) => {
    const page = event.state?.page;
    if (location.href !== here || !view.state) show(location.href, page);
    else if (page) {
      closeNewBatch();
      showPage(page);
    }
  });
  document.addEventListener('visibilitychange', countBatches);
}

// The page without a batch: at the root when the server redirects to no
// batch, or at a batch that cannot be shown, with `why`. It shows the Batches
// view, with "New batch" open if there is no batch. No state is polled; the
// list of batches reloads with each count.
async function showWorkspace(why = '') {
  document.body.classList.add('no-batch');
  document.body.inert = false;
  showPage('batches');
  if (why) showMessage(why);
  const listed = await request('batches', {kind: 'batches'});
  if (!listed) return;
  showBatches(listed);
  if (!view.batchData.rows.length) openNewBatch();
}

// The link of the header to the page that lists the workspaces, if the
// server names one.
async function linkHome() {
  const {ok, body} = await get('home', root()).catch(() => ({ok: false}));
  if (!ok || body.url === null) return;
  $('home').href = new URL(body.url, root()).href;
  $('home').hidden = false;
}

wire();
linkHome();
countBatches();
if (shownLabel()) poll();
else showWorkspace();
