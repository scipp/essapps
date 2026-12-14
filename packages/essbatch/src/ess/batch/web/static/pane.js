// The right pane: its four tabs, each about the batch shown or the rows
// selected.
import {$, h, query, toast} from './dom.js';
import {capitalized, statusClass} from './tables.js';
import {renderForm, summary} from './form.js';
import {headerFields, headerOf} from './list.js';
import {REDUCED_AGAIN, batchUrl, count, exportMethodOf, remember, root, selectedRows, verbed, view} from './view.js';
import {act, changeCount, pageUrl, queued, request} from './server.js';
import {rowsFrom} from './batches.js';

// The function of the page object of app.js that this module calls (see
// `wirePane`).
let show;

function wirePane(page) {
  ({show} = page);
  $('settings-apply').onclick = () => act('settings/apply');
  $('settings-discard').onclick = () => act('settings/discard');
  $('reduce-settings-changed').onclick = reduceSettingsChanged;
  $('batch-form').querySelector('h3').after(...headerFields('batch'));
  $('batch-form').onsubmit = saveBatch;
  $('remove-batch').onclick = removeBatch;
  $('clear-batch').onclick = () => clearOutputs([]);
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
}

const NOT_REMOVED = 'A dataset cannot be removed from this page.';

// Whether to go on with an action that reduces `n` rows: always, except on an
// export batch to SciCat, which asks first, since a dataset stays.
const confirmedUpload = (n) => exportMethodOf(view.state) !== 'catalogue' || confirm(`Export ${count(n)} to SciCat? ${NOT_REMOVED}`);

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
  const [page, at] = [pageUrl(), changeCount()];
  const done = await queued(() => request('batch/remove', {body: {clear}, page}));
  if (!done || at !== changeCount()) return;
  await show(next, null, 'replaceState');
  toast(done.notice);
}

// Clears the outputs of the rows `keys`, or of the whole batch if none.
function clearOutputs(keys) {
  const what = keys.length ? `the ${count(keys.length)} selected` : `the batch "${view.state.title}"`;
  if (confirm(`Clear the outputs of ${what}, to free disk space? ${REDUCED_AGAIN}`)) act('clear', {keys});
}

function replaceChanges() {
  return !view.state.settings_unapplied || confirm('The settings form holds changes that are not applied. Replace them?');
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

function reduceSettingsChanged() {
  const n = view.state.action.settings_changed;
  const question = `${view.state.action.verb} the ${count(n)} with changed settings again, with the settings now?`;
  if (exportMethodOf(view.state) === 'catalogue' ? confirmedUpload(n) : confirm(question)) act('reduce', {which: 'settings changed'});
}

export {wirePane, showTab, renderSettings, renderBatch, renderOutputsOf, renderPlot, loadRow, clearOutputs, replaceChanges, reduceSettingsChanged, confirmedUpload, NOT_REMOVED};
