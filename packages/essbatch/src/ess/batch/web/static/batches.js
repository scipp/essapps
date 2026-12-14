// The Batches view: the list of batches and the form "New batch"; and what
// the page says of a batch in several regions: where its rows come from, its
// unmet needs, its counts as pills.
import {$, h, query, toast} from './dom.js';
import {capitalized, statusClass} from './tables.js';
import {fillList, headerFields, headerOf, listRow, onChoose, sourceTable} from './list.js';
import {CHIPS, EXPORTS, REDUCED_AGAIN, batchUrl, count, shownLabel, view} from './view.js';
import {pageUrl, queued, refresh, request} from './server.js';

// The functions of the page object of app.js that this module calls (see
// `wireBatches`).
let choose;
let show;
let showPage;

function wireBatches(page) {
  ({choose, show, showPage} = page);
  const newBatch = $('new-batch');
  $('new-problem').before(...headerFields('new'));
  newBatch.elements.title.title = 'A batch made without a title has the title of its workflow.';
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
  newBatch.querySelector('[data-cancel]').onclick = cancelNewBatch;
  newBatch.addEventListener('keydown', (event) => event.key === 'Escape' && cancelNewBatch());
  $('clear-all').onclick = clearAll;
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

// Opens the form "New batch" for `placeholder`, with its source and the batch
// it reads, in the Batches view, as an entry of the history of its own: Back
// and Cancel return to the view before.
let newBatchEntry = false; // whether the form has an entry of the history of its own
function newBatchOf({spec, source, read, after}) {
  history.pushState(null, '', location.href);
  showPage('batches');
  openNewBatch(spec, {source, upstream: read ? {[read]: after} : {}});
  newBatchEntry = true;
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
  const page = pageUrl();
  const made = await queued(() => request(url, {body, say, page}));
  // The form's own entry of the history gives way to the new batch, so that
  // Back returns to the rows left.
  if (made) show(batchUrl(made.label), 'rows', newBatchEntry ? 'replaceState' : 'pushState');
  else button.disabled = false;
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

export {wireBatches, showBatches, showNames, drawBatches, drawFormUnmet, openNewBatch, closeNewBatch, newBatchOf, rowsFrom, unmetLines, pills};
