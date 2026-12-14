// A form from the nodes that the server sends (see forms.py). Each change
// goes to `edit` as {path, op, value}, and the server returns the whole form,
// which replaces this one.
import {h} from './dom.js';

// The value that each text or number input drew or sent last.
const drawnValue = new WeakMap();

// Returns `show(nodes, action)`, which draws the form of `nodes` into
// `container`, replacing the form shown, and returns the focus to the input of
// the same path. The new form waits while the focused input holds a typed
// value not yet sent, so that the caret stays and no half-typed value is
// sent. It also waits while an edit is in flight, since the response to that
// edit is newer. A waiting form is drawn once neither holds; it is never
// dropped. `edit` returns a promise that settles once its response is drawn.
// `action(node)` returns an element for the heading of a parameter, or null.
export function settingsForm(container, edit) {
  let given = null; // the nodes last given, as JSON
  let sending = 0; // the edits in flight
  let waiting = null; // draws the form given, while it waits
  const send = (change) => {
    given = null; // draw the response even if it equals this form
    sending += 1;
    Promise.resolve(edit(change)).finally(() => {
      sending -= 1;
      drawWaiting();
    });
  };
  // Draws the waiting form, if there is one and nothing holds it, and returns
  // the focus to `focused`.
  const drawWaiting = (focused = document.activeElement) => {
    const active = document.activeElement;
    const typed = container.contains(active) && drawnValue.has(active) && active.value !== drawnValue.get(active);
    if (!waiting || sending || typed) return;
    const draw = waiting;
    waiting = null;
    const path = container.contains(focused) ? focused.dataset.path : null;
    draw();
    if (path) container.querySelector(`[data-path='${CSS.escape(path)}']`)?.focus();
  };
  container.addEventListener('focusout', (event) => drawWaiting(event.relatedTarget));
  return (nodes, action = () => null) => {
    const json = JSON.stringify(nodes);
    if (json !== given) {
      given = json;
      waiting = () =>
        container.replaceChildren(
          ...nodes.map((node) =>
            h('section', {class: 'param'}, h('h3', {}, h('span', {text: node.label}), action(node)), ...body(node, send)),
          ),
        );
    }
    drawWaiting();
  };
}

function body(node, edit) {
  switch (node.kind) {
    case 'group':
      return node.children.map((child) => field(child, edit));
    case 'choice':
      return [node.selector && alternatives(node, edit), node.child && body(node.child, edit)].flat();
    case 'input':
      return [noted(node, control(node, edit))];
    case 'inputs':
      return [noted(node, inputs(node, edit))];
    case 'multiselect':
      return [noted(node, multiselect(node, edit))];
    case 'rows':
      return [h('p', {class: 'hint', text: `${rowCount(node)} rows. Edit them in the settings file.`})];
    default:
      return [];
  }
}

function field(node, edit) {
  const draw = {input: control, inputs, multiselect}[node.kind];
  if (draw) {
    const input = draw(node, edit);
    // The label of a multi-select names the group of boxes, not its first box.
    let target = null;
    if (node.kind !== 'multiselect') target = input.matches('input, select') ? input : input.querySelector('input, select');
    return h(
      'div',
      {class: `field${node.problem ? ' bad' : ''}`},
      h('label', {text: node.label, title: node.description, for: target?.id}),
      input,
      ...notes(node),
    );
  }
  return h('fieldset', {}, h('legend', {text: node.label}), ...body(node, edit));
}

// The problem at a field and its hint, each under the input.
const notes = (node) => [node.problem && h('span', {class: 'problem', text: node.problem}), node.hint && h('span', {class: 'hint', text: node.hint})];

function noted(node, element) {
  if (!node.problem && !node.hint) return element;
  return h('div', {class: `field bare${node.problem ? ' bad' : ''}`}, element, ...notes(node));
}

function alternatives(node, edit) {
  return h(
    'div',
    {class: 'alternatives', role: 'radiogroup', 'aria-label': node.label},
    node.alternatives.map((alternative) =>
      h('button', {
        type: 'button',
        role: 'radio',
        'aria-checked': String(alternative.value === node.chosen),
        'data-path': JSON.stringify([...node.path, `alternative:${alternative.value}`]),
        text: alternative.label,
        onclick: () => edit({path: node.path, op: 'choose', value: alternative.value}),
      }),
    ),
  );
}

const isSwitch = (node) => node.options.length === 2 && node.options.join() === 'True,False';

// A text or number input sends its value on `change` (Enter or leaving), if
// it differs from the value drawn or sent last (`drawnValue`). Escape
// restores that value.
function control(node, edit) {
  const path = JSON.stringify(node.path);
  const props = {id: `f-${path}`, 'data-path': path, 'aria-invalid': node.problem ? 'true' : null};
  const send = (value) => edit({path: node.path, op: 'set', value});
  let input;
  if (node.input === 'pick' && isSwitch(node)) {
    input = h('input', {...props, type: 'checkbox', checked: node.value === 'True'});
    input.addEventListener('change', () => send(input.checked ? 'True' : 'False'));
    return h('span', {class: 'switch'}, input);
  }
  if (node.input === 'pick') {
    input = h(
      'select',
      props,
      node.value == null && h('option', {value: '', text: 'Choose…'}),
      node.options.map((o) => h('option', {value: o, text: o, selected: o === node.value})),
    );
    input.addEventListener('change', () => send(input.value || null));
    return input;
  }
  const number = node.input === 'float' || node.input === 'int';
  input = h('input', {
    ...props,
    type: number ? 'number' : node.input === 'time' ? 'datetime-local' : 'text',
    step: node.input === 'int' ? '1' : number ? 'any' : null,
    value: node.value ?? '',
  });
  drawnValue.set(input, input.value);
  input.addEventListener('change', () => {
    if (input.value === drawnValue.get(input)) return;
    drawnValue.set(input, input.value);
    if (number) send(input.value === '' ? null : Number(input.value));
    else send(input.value);
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      input.value = drawnValue.get(input);
      input.blur();
    }
  });
  return input;
}

// A list: each element's input with a button that removes it, then a button
// that adds one. While the list is unset, "None" makes it the empty list.
function inputs(node, edit) {
  const button = (op, text, label, value = null) =>
    h('button', {
      type: 'button',
      class: 'quiet small',
      text,
      'aria-label': label,
      title: label,
      'data-path': JSON.stringify([...node.path, `${op}:${value ?? ''}`]),
      onclick: () => edit({path: node.path, op, value}),
    });
  const picks = node.elements.some((e) => e.input === 'pick');
  return h(
    'span',
    {class: `inputs${picks ? ' picks' : ''}`, id: `f-${JSON.stringify(node.path)}`},
    node.elements.map((element, i) => {
      const name = `${node.label} ${element.label}`;
      const input = control(element, edit);
      (input.matches('input, select') ? input : input.querySelector('input, select')).setAttribute('aria-label', name);
      return h('span', {class: 'element'}, input, button('remove', '×', `Remove ${name}`, i), element.problem && h('span', {class: 'problem', text: element.problem}));
    }),
    h(
      'span',
      {class: 'element'},
      button('add', '+ Add', `Add to ${node.label}`),
      node.unset && button('remove', 'None', `No ${node.label}`),
      !node.unset && node.elements.length === 0 && h('span', {class: 'hint', text: 'None'}),
    ),
  );
}

// A list of options: a box per option. Each tick sends the labels of the boxes
// ticked. While the list is unset, "None" makes it the empty list.
function multiselect(node, edit) {
  const ticked = node.value ?? [];
  const boxes = node.options.map((option) =>
    h('input', {type: 'checkbox', value: option, checked: ticked.includes(option), 'data-path': JSON.stringify([...node.path, `option:${option}`])}),
  );
  const send = () => edit({path: node.path, op: 'set', value: boxes.filter((b) => b.checked).map((b) => b.value)});
  return h(
    'span',
    {class: 'multiselect', role: 'group', 'aria-label': node.label, id: `f-${JSON.stringify(node.path)}`},
    boxes.map((box) => {
      box.addEventListener('change', send);
      return h('label', {}, box, box.value);
    }),
    node.unset &&
      h('button', {
        type: 'button',
        class: 'quiet small',
        text: 'None',
        'aria-label': `No ${node.label}`,
        title: `No ${node.label}`,
        'data-path': JSON.stringify([...node.path, 'none']),
        onclick: () => edit({path: node.path, op: 'set', value: []}),
      }),
  );
}

function rowCount(node) {
  const first = Object.values(node.columns)[0];
  return first ? first.length : 0;
}

// The form as text, a line per parameter, such as what a result was reduced
// with. `differs` lists the parameters to mark.
export function summary(nodes, differs = []) {
  return h(
    'dl',
    {class: 'summary'},
    nodes.map((node) => {
      const mark = differs.includes(node.path[0]) ? 'differs' : null;
      return [h('dt', {class: mark, text: node.label}), h('dd', {class: mark, text: text(node) || '—'})];
    }),
  );
}

// "From 2 Å" for the label "From (Å)" and the value 2.
function labelled(node) {
  const [, label, unit] = node.label.match(/^(.*) \((.+)\)$/) ?? [null, node.label, ''];
  return [label, text(node), unit].filter(Boolean).join(' ');
}

function text(node) {
  switch (node.kind) {
    case 'group':
      return node.children.map(labelled).join(', ');
    case 'choice': {
      const alternative = node.alternatives.find((a) => a.value === node.chosen);
      const inner = node.child ? text(node.child) : '';
      return node.selector ? [alternative?.label, inner].filter(Boolean).join(': ') : inner;
    }
    case 'input':
      return {True: 'yes', False: 'no'}[node.value] ?? String(node.value ?? '—');
    case 'inputs':
      return node.elements.map(text).join(', ') || 'none';
    case 'multiselect':
      return (node.value ?? []).join(', ') || 'none';
    case 'rows':
      return `${rowCount(node)} rows`;
    default:
      return '';
  }
}
