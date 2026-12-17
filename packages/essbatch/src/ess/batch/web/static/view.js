// The state of the page that more than one module reads, what it stores per
// browser tab, and the URLs of the page. No element of the page.

// The label of the batch whose page is shown; undefined at the root.
function shownLabel() {
  const found = location.pathname.match(/\/batches\/([^/]+)\/$/);
  return found ? decodeURIComponent(found[1]) : undefined;
}
const root = () => new URL(shownLabel() ? '../../' : './', location.href).href;

// Whether the page landed from the root, which redirects to its batch with
// the query `view=batches` (LANDED of api.py); drops the query from the
// address.
function landed() {
  const url = new URL(location.href);
  if (url.searchParams.get('view') !== 'batches') return false;
  history.replaceState(history.state, '', url.pathname);
  return true;
}
const batchUrl = (label) => new URL(`batches/${encodeURIComponent(label)}/`, root()).href;

// What the page stores in `sessionStorage`, so that a reload, or a return to
// a batch, shows the same: for the workspace, the view, the tab of the right
// pane, the labels of the batches shown, the latest first, and whether the
// network in the header is expanded; for each
// batch, the filter, the selection, the latest last, the active row, the sort,
// the title of the view of the results chosen ('' for the first), and the
// scales of the axes a person chose, by view title, such as
// {Transmission: {y: 'log'}}.
const WORKSPACE = ['page', 'tab', 'recent', 'expanded'];
const BATCH = ['filter', 'selected', 'active', 'sort', 'resultView', 'scales'];
const batchView = () => ({filter: 'all', selected: [], active: null, sort: [], resultView: '', scales: {}, ...remembered(location.pathname, BATCH)});

const view = {
  state: null,
  page: 'rows',
  tab: 'result',
  recent: [],
  expanded: false,
  ...remembered(new URL(root()).pathname, WORKSPACE),
  ...batchView(),
  batchData: null, // the list of batches last shown
  counts: null, // the counts of the rows of each batch, once counted
};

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

// What an export batch is, by its method, where its batch read is named.
const EXPORTS = {files: 'Files export', catalogue: 'SciCat export'};

// The verb of the primary button, as a running action shows it.
const VERBING = {Reduce: 'Reducing', Export: 'Exporting'};

// The verb of the primary button of the batch shown as the page says that a
// row went through it: "reduced" or "exported".
const verbed = () => ({Reduce: 'reduced', Export: 'exported'})[view.state.action.verb];

const CHIPS = ['all', 'ready', 'running', 'done', 'settings changed', 'outdated', 'failed', 'incomplete', 'cancelled', 'cleared'];

// The rows of the batch `label` by status, in the order of `CHIPS`, without
// 'all' and without statuses of no row. They come from the state for the
// batch shown, which is newer, else from the last count of the batches. Null
// for another batch while that count failed or could not count it.
function countsOf(label) {
  const n = label === view.state?.label ? view.state.counts : view.counts?.rows[label];
  return n ? Object.fromEntries(CHIPS.filter((s) => s !== 'all' && n[s]).map((s) => [s, n[s]])) : null;
}

// The number of rows of the counts `n` of `countsOf`; 0 for null.
const totalOf = (n) => Object.values(n ?? {}).reduce((sum, k) => sum + k, 0);

// Where the rows of `batch` come from, as data: the name of its row source,
// and the label and title of the batch of each read, both null for a removed
// one, with the column that chooses the rows if it is read only for that.
// Null for a batch made without a row source.
function readsOf(batch, batches) {
  if (!batch?.row_source) return null;
  return {
    source: batch.export ? EXPORTS[batch.export] : batch.row_source,
    reads: Object.entries(batch.upstream).map(([name, label]) => {
      const read = batches.find((b) => b.label === label);
      return {label: read ? label : null, title: read?.title ?? null, chosenBy: batch.chosen_by[name] ?? null};
    }),
  };
}

// The labels of the batch `label` and of the batches it is placed under,
// directly or through others, the nearest first.
function placedPath(label, batches) {
  const above = new Map(batches.map((b) => [b.label, b.placed_under]));
  const path = [label];
  for (let at = above.get(label); at; at = above.get(at)) path.push(at);
  return path;
}

// The export method of the batch shown; none if it is no export batch.
const exportMethodOf = (state) => state.batches.find((b) => b.label === state.label)?.export;

const REDUCED_AGAIN = 'The records stay, and a reduction of the same rows computes the outputs again. Rows of other batches that read these outputs must then be pointed to the new results.';

function selectedRows() {
  return view.state.rows.filter((row) => view.selected.includes(row.key));
}

export {view, remember, batchView, shownLabel, landed, root, batchUrl, count, CHIPS, countsOf, totalOf, readsOf, placedPath, VERBING, verbed, EXPORTS, exportMethodOf, selectedRows, REDUCED_AGAIN};
