// The page of a batch, at batches/<label>/. The server holds the rows, the
// settings and the results. The page draws the state the server sends and
// posts what a person does. Each action returns the state after it, and a
// poll every second shows results as they arrive. The page stores only view
// choices (see `remember` in view.js). The document loads once: a change of batch, by
// the list of batches, Back or Forward, happens in place (see `show`). The
// root without a batch, and the page of a batch that cannot be shown, show
// the workspace instead (see `showWorkspace`).
import {$, h, get, openMenu, query, toast} from './dom.js';
import {Grid, cellColumns, statusClass, statusColumn, titled} from './tables.js';
import {sourceTable} from './list.js';
import {CHIPS, VERBING, batchUrl, batchView, count, exportMethodOf, remember, root, selectedRows, shownLabel, verbed, view} from './view.js';
import {closeNewBatch, drawBatches, drawFormUnmet, openNewBatch, showBatches, showNames, wireBatches} from './batches.js';
import {expand, renderNetwork, revealShown, shownNow, wireHeader} from './header.js';
import {NOT_REMOVED, clearOutputs, confirmedUpload, loadRow, reduceSettingsChanged, renderBatch, renderOutputsOf, renderPlot, renderSettings, replaceChanges, showTab, wirePane} from './pane.js';
import {Offline, Unshown, act, changeBatch, changeCount, connect, download, pageUrl, refresh, request, setPage} from './server.js';

let rows; // the Grid of the rows

// Polls the state every second, with a banner while the server does not
// respond. If the server rejects the first state, or the batch is gone, the
// page shows why, and the batches. A change of batch starts a
// poll of its own and ends this one, so that one poll runs at a time.
async function poll(at = changeCount()) {
  if (at !== changeCount()) return;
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
// close; a response that would draw the batch before is dropped
// (`changeBatch` in server.js). The page ignores clicks (`inert`) until the
// first state is drawn. Resolves once the first state is drawn, to whether
// the page shows it: false after a later change of batch, or without a batch.
async function show(url, page, how) {
  document.activeElement?.blur();
  const at = changeBatch();
  document.body.inert = true;
  if (how) history[how](null, '', url);
  if (!shownLabel()) {
    const home = await fetch(location.href).catch(() => null);
    if (at !== changeCount()) return false;
    if (home?.redirected) history.replaceState(null, '', home.url);
  }
  setPage(location.href);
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
  if (shownLabel()) await poll(at);
  else showWorkspace();
  return at === changeCount() && view.state !== null;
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

function stopFollowing() {
  const question = `Stop following? Rows that arrive later are then added to "${view.state.title}" only when it follows again, or with "Add rows from the source".`;
  if (confirm(question)) act('follow/stop');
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

// Wiring

function closeAdd() {
  $('add-form').hidden = true;
  showAddRow();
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

// The number of rows that each entry of the menu of the primary button reduces.
function toReduce(which) {
  const {action} = view.state;
  return {remaining: action.remaining, all: action.again, selected: view.selected.length}[which];
}

function wire() {
  const page = {choose, show, showPage, say: showMessage};
  wireBatches(page);
  wirePane(page);
  wireHeader(page);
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
  $('relist').onclick = () => act('relist');
  $('add-rows-open').onclick = openAddRows;
  $('replace-rows-open').onclick = openReplaceRows;
  $('remove').onclick = () => act('rows/remove', {keys: view.selected});
  $('clear').onclick = () => clearOutputs(view.selected);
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
    if (location.href !== pageUrl() || !view.state) show(location.href, page);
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

connect({
  render,
  acted: (state) => {
    hideMessage();
    render(state);
    if (state.notice) toast(state.notice);
  },
  say: showMessage,
});
wire();
linkHome();
countBatches();
if (shownLabel()) poll();
else showWorkspace();
