// Helpers that know the browser and nothing of batches: elements (`h`, `s`,
// `$`), `redraw`, menus, the calls of the API, files, the toast.

const $ = (id) => document.getElementById(id);

// The data that each element drawn by `redraw` shows, as JSON.
const drawn = new WeakMap();

// Draws `data` into `el` by `draw(el, data)`, unless `el` shows equal data
// already, so that a poll that changes nothing keeps the focus, an open menu
// and a text selection in `el`. `draw` shows nothing but `data`; a handler it
// attaches may read the state when it runs. Only `redraw` writes the children
// of `el`. If the focus was on an element with a `data-key` in `el`, it moves
// to the element of the same key that `draw` made. Returns whether it drew.
export function redraw(el, data, draw) {
  const json = JSON.stringify(data);
  if (drawn.get(el) === json) return false;
  drawn.set(el, json);
  const focused = document.activeElement;
  const key = el.contains(focused) ? focused.dataset.key : undefined;
  draw(el, data);
  if (key !== undefined && document.activeElement !== focused) {
    el.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({preventScroll: true});
  }
  return true;
}

// h('button', {class: 'primary', onclick: f}, 'Reduce') returns a button.
// A prop that starts with "on" adds an event handler. `class` and `text` set
// the class and the text. Any other prop sets an attribute, omitted if false
// or null.
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
    else if (name === 'class') el.className = value;
    else if (name === 'text') el.textContent = value;
    else if (value === true) el.setAttribute(name, '');
    else if (value !== false && value != null) el.setAttribute(name, value);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

// s('path', {d: 'M0,0 L8,4'}) returns an SVG element with these attributes.
export function s(tag, attributes = {}, ...children) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
  el.append(...children);
  return el;
}

// Each call returns {ok, status, body} and does not throw on an error status.
// A file is sent as raw bytes, anything else as JSON. `path` is relative to
// the API next to the page at `page`, so that the page works under any URL
// prefix.
async function call(method, path, body, page) {
  const init = {method, headers: {}};
  if (body !== undefined) {
    const raw = body instanceof Blob;
    init.headers['Content-Type'] = raw ? 'application/octet-stream' : 'application/json';
    init.body = raw ? body : JSON.stringify(body);
  }
  const response = await fetch(new URL(`api/${path}`, page), init);
  const isJson = response.headers.get('Content-Type')?.includes('json');
  return {
    ok: response.ok,
    status: response.status,
    body: isJson ? await response.json() : await response.blob(),
  };
}

export const get = (url, page) => call('GET', url, undefined, page);
export const post = (url, body, page) => call('POST', url, body, page);

export function query(params) {
  const search = new URLSearchParams();
  for (const [name, values] of Object.entries(params)) {
    for (const value of [].concat(values)) search.append(name, value);
  }
  return search.toString();
}

export function save(blob, name) {
  const url = URL.createObjectURL(blob);
  h('a', {href: url, download: name}).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Shows `text` in the element #toast for a few seconds.
let toastTimer;
export function toast(text) {
  const box = document.getElementById('toast');
  box.textContent = text;
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (box.hidden = true), 3500);
}

function openMenu(menu) {
  const items = menu.querySelector('.menu-items');
  const open = items.hidden;
  document.querySelectorAll('.menu-items').forEach((m) => (m.hidden = true));
  items.hidden = !open;
}

export {$, openMenu};
