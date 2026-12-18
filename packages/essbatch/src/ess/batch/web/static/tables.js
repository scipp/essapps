// A table of rows by `key`, on Tabulator. The boxes at the left select rows.
// One of the rows selected is active, none if none is selected: the row that
// a view of one row shows. A row selected by its box becomes active. Rows
// selected at once, as by the box in the header, leave the active row as it
// is, or make the top row shown active if none was selected. If the active
// row is no longer selected, the row selected latest among those left
// becomes active. A click on a cell that is not edited, outside a control in it:
//
// | rows selected | click on            | effect                          |
// |---------------|---------------------|---------------------------------|
// | none or one   | any row             | selects that row alone          |
// | several       | a row selected      | makes it active                 |
// | several       | a row not selected  | nothing                         |
//
// A click on an editable cell opens its editor (see `cellEditor`). Which rows
// an edit writes to is the caller's choice (see `edit`).
import {TabulatorFull as Tabulator, EditModule, TooltipModule} from './vendor/tabulator_esm.min.js';
import {h} from './dom.js';

// Tabulator's edit module (`focusScrollAdjust`) scrolls the whole row of an
// opened editor into view, even if nearly all of it shows. The editor scrolls
// itself instead, only if less than half of the row shows (see `cellEditor`).
class Edit extends EditModule {
  focusScrollAdjust() {}
}
Tabulator.registerModule(Edit);

// Tabulator inserts a tooltip string as HTML. Every tooltip, of a cell or of a
// header, passes through `loadTooltip`, so here a string becomes an element
// that holds it as text.
class Tooltip extends TooltipModule {
  loadTooltip(event, target, tip) {
    const make = typeof tip === 'function' ? tip : () => tip;
    super.loadTooltip(event, target, (e, component, onRendered) => {
      const text = make(e, component, onRendered);
      return typeof text === 'string' && text ? h('div', {text}) : text;
    });
  }
}
Tabulator.registerModule(Tooltip);

// Tabulator inserts a column title as HTML, and a title can come from the header
// of an uploaded table. A formatter that returns a node writes it as text.
export const titled = (title) => ({title, titleFormatter: () => document.createTextNode(title)});

const matching = (options, text) =>
  options.filter((o) => o.toLowerCase().includes(text.trim().toLowerCase()));

// The entry of a list of options that empties the cell. It is marked and
// picked as this object, so that an option with the same text is not it.
const EMPTY = {};

// The list of options under the editor of a pick. The editor writes the
// marked option. Typing filters the list and marks the first option left.
// `empty` is the text of the entry `EMPTY`. If given, the list starts with that
// entry while nothing is typed.
class Choices {
  constructor(options, empty, at, pick) {
    this.options = options;
    this.empty = empty;
    this.shown = options;
    this.marked = -1;
    this.element = h('ul', {class: 'choices', role: 'listbox'});
    // Keep the focus in the editor: a blur would close it.
    this.element.addEventListener('mousedown', (event) => event.preventDefault());
    const box = at.getBoundingClientRect();
    const below = window.innerHeight - box.bottom > 200 || box.top < 200;
    Object.assign(this.element.style, {
      left: `${box.left}px`,
      minWidth: `${box.width}px`,
      ...(below ? {top: `${box.bottom}px`} : {bottom: `${window.innerHeight - box.top}px`}),
    });
    this.pick = pick;
    document.body.append(this.element);
  }

  // With `current`, shows all options and marks `current`. Without, shows
  // those that contain `text`.
  show(text, current) {
    const empty = this.empty && !text.trim() ? [EMPTY] : [];
    this.shown = [...empty, ...(current === undefined ? matching(this.options, text) : this.options)];
    this.marked = current === undefined ? (text.trim() && this.shown.length ? 0 : -1) : this.shown.indexOf(current);
    this.element.replaceChildren(
      ...this.shown.map((o, i) =>
        h('li', {
          role: 'option',
          class: o === EMPTY ? 'clear' : null,
          text: o === EMPTY ? this.empty : o,
          'aria-selected': i === this.marked ? 'true' : null,
          onclick: () => this.pick(o),
        }),
      ),
    );
    this.element.children[this.marked]?.scrollIntoView({block: 'nearest'});
  }

  move(by) {
    if (!this.shown.length) return;
    this.marked = Math.min(Math.max(this.marked + by, 0), this.shown.length - 1);
    this.element.querySelector('[aria-selected]')?.removeAttribute('aria-selected');
    this.element.children[this.marked].setAttribute('aria-selected', 'true');
    this.element.children[this.marked].scrollIntoView({block: 'nearest'});
  }

  get value() {
    return this.shown[this.marked];
  }

  remove() {
    this.element.remove();
  }
}

// The editor of a cell: a text input that opens at the value of the cell, all
// selected, so that typing replaces it. Enter, Tab or leaving writes. Escape,
// unchanged text, or an empty cell left empty writes nothing. A pick lists
// what `options()` returns when the editor opens; if the cell holds a value, the
// list starts with an entry that empties it. `say` shows why a value is not
// written. `at` is where a row holds its cells: `cells`, or `shown` for the
// columns shown from a batch read.
function cellEditor(column, options, say, at) {
  const {type} = column.editor;
  return (cell, onRendered, success, cancel) => {
    const held = cell.getData()[at][column.name];
    const start = (type === 'select' ? held.value : held.full_text) || column.default_full_text || '';
    const input = h('input', {
      type: 'text',
      class: 'cell-editor',
      value: start,
      inputmode: type === 'number' ? 'decimal' : null,
      spellcheck: 'false',
      autocomplete: 'off',
      'aria-label': column.title,
    });
    let choices = null;
    let open = true;
    const close = (write, picked) => {
      if (!open) return;
      open = false;
      const text = input.value.trim();
      const value = picked ?? choices?.value;
      choices?.remove();
      if (!write) return cancel();
      if (value === EMPTY) return success(null);
      // An option clicked while nothing is typed is a choice, not an empty cell.
      if (picked !== undefined) return picked === held.value ? cancel() : success(picked);
      if (text === '') return held.value == null ? cancel() : success(null);
      if (type === 'select' && value !== undefined) return value === held.value ? cancel() : success(value);
      if (text === start) return cancel();
      if (type === 'select') {
        say(`${column.title}: no option matches ${text}, so nothing was written.`);
        return cancel();
      }
      if (type === 'number' && !Number.isFinite(Number(text))) {
        say(`${column.title}: ${text} is not a number, so nothing was written.`);
        return cancel();
      }
      return success(type === 'number' ? Number(text) : text);
    };
    onRendered(() => {
      if (type === 'select') {
        const fallback = column.default_full_text;
        // The entry names what the emptied cell shows, if anything.
        const empty = held.value == null ? null : fallback ? `(empty: ${fallback})` : '(empty)';
        choices = new Choices(options(), empty, cell.getElement(), (o) => close(true, o));
        choices.show('', held.value);
      }
      const row = cell.getRow().getElement().getBoundingClientRect();
      const view = cell.getTable().element.querySelector('.tabulator-tableholder').getBoundingClientRect();
      const shown = Math.min(row.bottom, view.bottom) - Math.max(row.top, view.top);
      input.focus({preventScroll: shown > row.height / 2});
      input.select();
    });
    input.addEventListener('input', () => choices?.show(input.value));
    input.addEventListener('keydown', (event) => {
      // Without `preventDefault`, the Enter would also press a button that
      // the edit focuses, such as in a dialog that asks which rows to write.
      if (event.key === 'Enter') {
        event.preventDefault();
        close(true);
      }
      if (event.key === 'Escape') close(false);
      if (choices && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        event.preventDefault();
        event.stopPropagation();
        choices.move(event.key === 'ArrowDown' ? 1 : -1);
      }
    });
    // Tab is left to the table: it opens the next cell, and the blur closes
    // this editor.
    input.addEventListener('blur', () => close(true));
    return input;
  };
}

// A cell of a column shown from a batch read is edited only where it links to
// one row there, which `home` names.
const editableShown = (column, at) => (cell) => Boolean(cell.getData()[at][column.name]?.home);

function editorOf(column, options, say, at) {
  if (!['select', 'number', 'text'].includes(column.editor?.type)) return {editable: false};
  const editor = cellEditor(column, options, say, at);
  return column.home ? {editor, editable: editableShown(column, at)} : {editor};
}

function cellFormatter(column, at) {
  return (cell) => {
    // A row drawn before the rows of new columns arrive has no such cell.
    const c = cell.getData()[at][column.name] ?? {};
    const element = cell.getElement();
    element.classList.toggle('bad', Boolean(c.problem));
    if (column.home) element.classList.toggle('editable', Boolean(column.editor && c.home));
    const shown = c.text
      ? h('span', {class: 'text', text: c.text})
      : h('span', {class: 'text muted', text: c.problem ? 'missing' : column.default || '—'});
    return h('span', {class: 'cell'}, shown);
  };
}

// The tooltip of a cell: its full label, then the outputs it refers to as
// `RECORD.OUTPUT`.
function cellTooltip(column, at) {
  return (event, cell) => {
    const c = cell.getData()[at][column.name] ?? {};
    const label = c.full_text || column.default_full_text;
    return c.problem || (c.outputs?.length ? `${label}\n${c.outputs.join(', ')}` : label);
  };
}

// The width in pixels of `title` as the header of a column draws it, measured
// in the page, since it depends on the fonts of the machine.
function titleWidth(title) {
  const ruler = h('span', {class: 'header-ruler', 'aria-hidden': 'true', text: title});
  document.body.append(ruler);
  const width = Math.ceil(ruler.getBoundingClientRect().width);
  ruler.remove();
  return width;
}

// Tabulator columns for the columns {name, title, description, editor,
// default, default_full_text} that the server sends. `current()` returns the
// columns of the state shown, whose options an editor lists. `menu(column)`, if given, returns the
// items of the header menu, in the form of Tabulator's `headerMenu`. `at` is
// where a row holds the cells of the columns (see `cellEditor`). A column
// shown from a batch read names that batch, `home_title`, in its header.
// A column is at least as wide as its header, so that the title shows whole,
// and gets a share of the free width by that width. Where the columns do not
// fit, the grid scrolls.
export function cellColumns(columns, {current, say, menu, at = 'cells'}) {
  const options = (column) => () => current().find((c) => c.name === column.name).editor.options;
  return columns.map((column) => {
    const items = menu?.(column) ?? [];
    const from = column.home ? `from ${column.home_title}` : null;
    const header = titleWidth([column.title, from].filter(Boolean).join(' ')) + (items.length ? 52 : 16);
    return {
      ...titled(column.title),
      ...(from && {titleFormatter: () => h('span', {}, column.title, ' ', h('small', {text: from}))}),
      headerTooltip: [column.title, capitalized(from), column.description].filter(Boolean).join('\n'),
      field: `${at}.${column.name}.value`,
      minWidth: Math.max(96, header),
      widthGrow: Math.max(1, header / 96),
      headerSort: false,
      // The formatter marks a cell of a column shown editable, where it is.
      cssClass: column.editor ? `${column.home ? '' : 'editable '}${column.editor.type}` : '',
      formatter: cellFormatter(column, at),
      tooltip: cellTooltip(column, at),
      ...(items.length > 0 && {headerMenu: items}),
      ...editorOf(column, options(column), say, at),
    };
  });
}

export class Grid {
  // `columns` are Tabulator columns. `edits` maps the field of each editable
  // column to the column as the server sends it. An edit calls `edit` with
  // the key of its row, that column and the value. If `edit` returns false,
  // or a promise of false, the cell shows its earlier value again. `select` is
  // called with the keys selected, the latest last, and the active key, at
  // each change of either.
  constructor(element, {columns, edits, edit, select, sorted, placeholder}) {
    this.element = element;
    this.edits = edits;
    this.onSelect = select;
    this.order = []; // the keys selected, the latest last
    this.active = null;
    this.marked = null; // the element of the row drawn as active
    this.announced = '';
    this.json = new Map(); // each row as last drawn, as JSON
    this.pending = null;
    this.quiet = false;
    this.empty = h('div', {class: 'empty', text: placeholder}); // a caller may change its text
    this.table = new Tabulator(element, {
      index: 'key',
      height: '100%',
      layout: 'fitColumns',
      selectableRows: 'highlight',
      editTriggerEvent: 'click',
      placeholder: this.empty,
      rowHeader: {
        formatter: 'rowSelection',
        titleFormatter: 'rowSelection',
        titleFormatterParams: {rowRange: 'active'},
        headerSort: false,
        resizable: false,
        width: 36,
        hozAlign: 'center',
        headerHozAlign: 'center',
      },
      columns,
    });
    this.built = new Promise((resolve) => this.table.on('tableBuilt', resolve));
    this.updated = this.built;
    this.table.on('renderComplete', () => this.fit());
    this.built.then(() => new ResizeObserver(() => this.fit()).observe(this.table.rowManager.element));
    this.table.on('rowSelectionChanged', () => this.quiet || this.announce());
    this.table.on('cellClick', (event, cell) => {
      const {editor, editable} = cell.getColumn().getDefinition();
      if (editor && editable?.(cell) !== false) return;
      if (event.target.closest('a, button, input, select, textarea, .tabulator-row-header')) return;
      this.clicked(cell.getRow());
    });
    this.table.on('dataSorted', (sorters) =>
      sorted?.(sorters.map((s) => ({column: s.field, dir: s.dir}))),
    );
    this.table.on('cellEdited', (cell) => {
      const key = cell.getRow().getData().key;
      Promise.resolve(edit(key, this.edits[cell.getField()], cell.getValue())).then((done) => done === false && cell.restoreOldValue());
      this.closed();
    });
    this.table.on('cellEditCancelled', () => this.closed());
  }

  async setColumns(columns, edits) {
    await this.built;
    this.edits = edits;
    this.table.setColumns(columns);
  }

  // Space below the last row, so that the rows scroll by whole rows and the
  // top row shows whole at the end. A margin, since the renderer sets the
  // padding itself, to stand for the rows it does not draw.
  fit() {
    const holder = this.table.rowManager.element;
    const rows = holder.querySelector('.tabulator-table');
    const height = rows?.querySelector('.tabulator-row')?.offsetHeight;
    if (!height) return;
    const over = rows.offsetHeight - holder.clientHeight;
    rows.style.marginBottom = over > 0 ? `${(height - (over % height)) % height}px` : '0px';
  }

  selected() {
    return this.table.getSelectedData().map((row) => row.key);
  }

  // A click on a cell of `row` with no editor (see the top of this module).
  clicked(row) {
    const key = row.getData().key;
    const selected = this.selected();
    if (selected.length > 1) {
      if (!selected.includes(key)) return;
      this.active = key;
    } else {
      this.quiet = true;
      try {
        this.table.deselectRow();
        row.select();
      } finally {
        this.quiet = false;
      }
    }
    this.announce();
  }

  // Brings the order of the keys selected and the active key up to date with
  // the rows selected, marks the active row, and calls `select` if either
  // changed.
  announce() {
    const keys = this.selected();
    const kept = this.order.filter((key) => keys.includes(key));
    const added = keys.filter((key) => !kept.includes(key));
    this.order = [...kept, ...added];
    if (added.length === 1) this.active = added[0];
    else if (!keys.includes(this.active)) {
      const top = this.table.getRows('active').find((row) => added.includes(row.getData().key));
      this.active = kept.at(-1) ?? top?.getData().key ?? added[0] ?? null;
    }
    this.markActive();
    const announced = JSON.stringify([this.order, this.active]);
    if (announced === this.announced) return;
    this.announced = announced;
    this.onSelect(this.order, this.active);
  }

  // A Tabulator row keeps its element while it exists, also while scrolled
  // out of view, so the class stays until the row is gone or another is
  // active.
  markActive() {
    this.marked?.classList.remove('active-row');
    this.marked?.removeAttribute('aria-current');
    const row = this.table.getSelectedRows().find((r) => r.getData().key === this.active);
    this.marked = row?.getElement() ?? null;
    this.marked?.classList.add('active-row');
    this.marked?.setAttribute('aria-current', 'true');
    this.element.classList.toggle('several-selected', this.order.length > 1);
  }

  editing() {
    return Boolean(this.element.querySelector('.tabulator-editing'));
  }

  closed() {
    setTimeout(() => this.pending && this.update(...this.pending));
  }

  // Shows `rows` and keeps the selection. While a cell is edited, the rows
  // wait until the editor closes. `start`, {selected, active, filter, sort},
  // is for the rows of another table, such as another batch: they replace the
  // rows shown, from the top, with the selection, active row, status filter
  // and sort of `start`.
  update(rows, start) {
    this.updated = this.draw(rows, start);
    return this.updated;
  }

  // Scrolls to the row of `key` once it is drawn, unless the filter hides it.
  async reveal(key) {
    await this.updated;
    await this.table.scrollToRow(key, 'nearest', false).catch(() => {});
  }

  // Removes the rows gone, updates those changed, and adds the new ones at
  // their place in `rows`. Other rows are not drawn again. These Tabulator
  // calls do not filter or sort, so the filter and sort are applied again
  // after them. The table is replaced instead if it has no rows yet, where
  // adding takes quadratic time, or if the remaining rows changed order. While
  // a cell is edited, the rows wait in `pending`, with the `start` of any rows
  // that waited before them.
  async draw(rows, start) {
    await this.built;
    this.pending = [rows, start ?? this.pending?.[1]];
    if (this.editing()) return;
    this.pending = null;
    const keys = new Set(rows.map((row) => row.key));
    const before = this.table.getData().map((row) => row.key);
    const had = new Set(before);
    const kept = rows.filter((row) => had.has(row.key));
    const stay = before.filter((key) => keys.has(key));
    const gone = before.filter((key) => !keys.has(key));
    const json = new Map(rows.map((row) => [row.key, JSON.stringify(row)]));
    this.quiet = true;
    try {
      await this.keepFocus(async () => {
        if (!start && before.length && kept.every((row, i) => row.key === stay[i])) {
          if (gone.length) await this.table.deleteRow(gone);
          // Each row changed is drawn again whole: a cell shows more than the
          // value Tabulator compares.
          const changed = kept.filter((row) => this.json.get(row.key) !== json.get(row.key));
          if (changed.length) await this.table.updateData(changed);
          for (const row of changed) this.table.getRow(row.key).reformat();
          // New rows next to each other are added at once, after the row
          // before them, or at the top.
          for (let i = 0, end; i < rows.length; i = end) {
            end = i + 1;
            if (had.has(rows[i].key)) continue;
            while (end < rows.length && !had.has(rows[end].key)) end++;
            await this.table.addData(rows.slice(i, end), i === 0, rows[i - 1]?.key);
          }
          if (gone.length || changed.length || kept.length < rows.length) this.table.refreshFilter();
        } else {
          const selected = (start?.selected ?? this.selected()).filter((key) => keys.has(key));
          if (start) {
            this.setFilter(start.filter);
            const fields = this.table.getColumns().map((c) => c.getField());
            this.table.setSort(start.sort.filter((s) => fields.includes(s.column)));
            this.table.deselectRow();
            [this.order, this.active] = [selected, start.active];
            // `select` is called if the rows drawn differ from what `start`
            // holds, not from what the batch before announced.
            this.announced = JSON.stringify([start.selected, start.active ?? null]);
            await this.table.setData(rows);
          } else await this.table.replaceData(rows);
          if (selected.length) this.table.selectRow(selected);
        }
        this.deselectHidden();
      });
    } finally {
      this.quiet = false;
    }
    this.json = json;
    this.announce();
  }

  // Runs `work`, which may draw rows again, and returns the keyboard focus to
  // the control it was on in a cell: the first element of its tag in the cell
  // at the same position in the row of the same key.
  async keepFocus(work) {
    const active = document.activeElement;
    const cell = active.closest?.('.tabulator-cell');
    const row = cell && this.table.getRows('visible').find((r) => r.getElement().contains(cell));
    if (!row) return work();
    const key = row.getData().key;
    const at = [...row.getElement().querySelectorAll('.tabulator-cell')].indexOf(cell);
    await work();
    if (document.activeElement === active) return;
    // `getRow` returns false for a row no longer in the table.
    const again = (this.table.getRow(key) || null)?.getElement().querySelectorAll('.tabulator-cell')[at];
    again?.querySelector(active.tagName)?.focus({preventScroll: true});
  }

  async filter(status) {
    await this.built;
    this.setFilter(status);
    this.deselectHidden();
  }

  setFilter(status) {
    if (status === 'all') this.table.clearFilter();
    else this.table.setFilter('status', '=', status);
  }

  deselectHidden() {
    const shown = new Set(this.table.getRows('active').map((row) => row.getData().key));
    const hidden = this.selected().filter((key) => !shown.has(key));
    if (hidden.length) this.table.deselectRow(hidden);
  }
}

export const capitalized = (text) => text && `${text[0].toUpperCase()}${text.slice(1)}`;

// A status may contain a space, as in "settings changed".
export const statusClass = (status) => `st-${status.replaceAll(' ', '-')}`;

const STATUS_ORDER = ['failed', 'incomplete', 'outdated', 'cancelled', 'cleared', 'ready', 'running', 'settings changed', 'done'];

// As wide as a pill with the mark "newer". Which settings changed shows in
// the cell once a person widens the column; the tooltip has it too.
export const statusColumn = {
  title: 'Status',
  field: 'status',
  width: 144,
  minWidth: 144,
  sorter: (a, b) => STATUS_ORDER.indexOf(a) - STATUS_ORDER.indexOf(b),
  formatter: (cell) => {
    const row = cell.getData();
    return h(
      'span',
      {class: 'status'},
      h('span', {class: `pill ${statusClass(row.status)}`}, row.status),
      row.newer && h('span', {class: 'newer', text: 'newer'}),
      row.changed && h('span', {class: 'changed', text: row.changed}),
    );
  },
  tooltip: (event, cell) => {
    const {reason, newer} = cell.getData();
    return [reason, capitalized(newer)].filter(Boolean).join('\n');
  },
};
