// The Rows view: the toolbar, the chips, the grid of rows and its footer,
// their dialogs, and the Files menu.
import {$, h, openMenu, query} from './dom.js';
import {Grid, cellColumns, statusClass, statusColumn, titled} from './tables.js';
import {sourceTable} from './list.js';
import {CHIPS, VERBING, count, exportMethodOf, remember, selectedRows, verbed, view} from './view.js';
import {act, download, request} from './server.js';
import {NOT_REMOVED, clearOutputs, confirmedUpload, loadRow, reduceSettingsChanged, renderPlot, replaceChanges, showTab} from './pane.js';

let rows; // the Grid of the rows

// The function of the page object of app.js that this module calls (see
// `wireRows`).
let showMessage;

function wireRows(page) {
  ({say: showMessage} = page);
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
}

const hasGrid = () => rows !== undefined;

function updateRows(list, start) {
  rows.update(list, start);
}

function redrawGrid() {
  rows?.built.then(() => rows.table.redraw());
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

function closeAdd() {
  $('add-form').hidden = true;
  showAddRow();
}

// The number of rows that each entry of the menu of the primary button reduces.
function toReduce(which) {
  const {action} = view.state;
  return {remaining: action.remaining, all: action.again, selected: view.selected.length}[which];
}

export {wireRows, hasGrid, build, showColumns, updateRows, redrawGrid, renderAction, renderChips, renderFollow, renderSelection, closeAdd};
