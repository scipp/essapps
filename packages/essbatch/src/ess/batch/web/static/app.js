// Starts the page, changes the batch and the view shown, polls the state and
// the counts, shows the message, and hands each state to the regions. Draws
// no region.
//
// The page of a batch, at batches/<label>/. The server holds the rows, the
// settings and the results. The page draws the state the server sends and
// posts what a person does. Each action returns the state after it, and a
// poll every second shows results as they arrive. The page stores only view
// choices (see `remember` in view.js). The document loads once: a change of batch, by
// the list of batches, Back or Forward, happens in place (see `show`). The
// root without a batch, and the page of a batch that cannot be shown, show
// the workspace instead (see `showWorkspace`).
import {$, h, get, toast} from './dom.js';
import {VERBING, batchUrl, batchView, remember, root, shownLabel, verbed, view} from './view.js';
import {closeNewBatch, drawBatches, drawFormUnmet, openNewBatch, showBatches, showNames, wireBatches} from './batches.js';
import {expand, renderNetwork, revealShown, shownNow, wireHeader} from './header.js';
import {loadRow, renderBatch, renderOutputsOf, renderSettings, wirePane} from './pane.js';
import {build, closeAdd, hasGrid, redrawGrid, renderAction, renderChips, renderFollow, renderSelection, showColumns, updateRows, wireRows} from './rows.js';
import {Offline, Unshown, changeBatch, changeCount, connect, pageUrl, refresh, request, setPage} from './server.js';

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
  const built = !hasGrid();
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
  updateRows(state.rows, old ? undefined : {selected: view.selected, filter: view.filter, sort: view.sort});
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

// Wiring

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
  else redrawGrid();
  renderNetwork();
}

function wire() {
  const page = {choose, show, showPage, say: showMessage};
  wireBatches(page);
  wirePane(page);
  wireHeader(page);
  wireRows(page);
  document.querySelector('#message .close').onclick = () => {
    view.dismissed = shownMessage;
    hideMessage();
  };

  document.querySelectorAll('[data-view]').forEach((button) => (button.onclick = () => showPage(button.dataset.view)));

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
