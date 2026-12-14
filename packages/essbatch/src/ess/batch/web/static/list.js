// Rows of a list drawn as a table: a batch, a workspace, or a row of a row
// source; the fields Title and Description. A page adds its own columns.

import {h} from './dom.js';

// The handler of a click on a row of a list, or on a link that behaves as its
// title. A click on the title with a modifier key is left to the browser,
// which opens a new tab or window. So is a middle click, which fires no
// `click`. The name and the description are text to select, so a click on
// them, or one that ends a text selection, does nothing. Any other click calls
// `open(onTitle)`, with whether it was on the title, in place of following the
// link.
export function onChoose(open) {
  return (event) => {
    const title = event.target.closest('a');
    if (title && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)) return;
    if (event.target.closest('.text') || getSelection().toString()) return;
    event.preventDefault();
    open(Boolean(title));
  };
}

// The row of `item`, {name, title, description}, whose title links to `href`,
// followed by `cells`.
export function listRow(item, href, open, ...cells) {
  return h(
    'tr',
    {class: 'item', 'data-name': item.name, onclick: onChoose(open)},
    h(
      'td',
      {},
      h('a', {href, text: item.title}),
      ' ', // so that a double click selects the name alone
      h('small', {class: 'text', text: item.name}),
      item.description && h('div', {class: 'hint text description', text: item.description}),
    ),
    ...cells,
  );
}

// Fills the body of `table` with `row(item)` for each of `items`, or with the
// hint `empty`. Only when the items changed, so that the keyboard focus, a text
// selection and a click are not lost. Returns the rows.
export function fillList(table, items, row, empty) {
  const body = table.tBodies[0];
  const listed = JSON.stringify(items);
  if (listed !== body.listed) {
    body.listed = listed;
    const columns = table.tHead.rows[0].cells.length;
    const none = h('tr', {}, h('td', {class: 'hint', colspan: columns, text: empty}));
    body.replaceChildren(...(items.length ? items.map(row) : [none]));
  }
  return body.querySelectorAll('tr.item');
}

// The fields Title and Description of a form, with the ids `${prefix}-title`
// and `${prefix}-description`.
export function headerFields(prefix) {
  return [
    h('div', {class: 'field'}, h('label', {for: `${prefix}-title`, text: 'Title'}), h('input', {type: 'text', id: `${prefix}-title`, name: 'title'})),
    h(
      'div',
      {class: 'field'},
      h('label', {for: `${prefix}-description`, text: 'Description'}),
      h('textarea', {id: `${prefix}-description`, name: 'description', rows: 3}),
    ),
  ];
}

// The title and the description of a form with `headerFields`, trimmed.
export function headerOf(form) {
  const {title, description} = form.elements;
  return {title: title.value.trim(), description: description.value.trim()};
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

export {sourceTable};
