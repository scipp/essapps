// Every request to the server: the order in which actions are sent, and
// which answers are dropped. No element of the page.
import {get, post, query, save} from './dom.js';
import {batchUrl, view} from './view.js';

// What app.js hands over once (see `connect`): `render` draws a state that
// `refresh` fetched, `acted` draws the state that an action returned, and
// `showMessage` is the default `say` of `request` and `act`.
let render;
let acted;
let showMessage;
function connect(given) {
  ({render, acted, say: showMessage} = given);
}

// The page shown, whose API the requests go to, and the count of changes of
// batch (see `show` in app.js). A state that arrives after a change belongs to the
// batch before and is not drawn.
let here = location.href;
let changes = 0;

// Runs `task` after the actions sent before it, so that the server receives
// them in the order a person did them, such as an edit at the blur of an
// input and the click on Apply that moved the focus.
let queue = Promise.resolve();
function queued(task) {
  const done = queue.then(task);
  queue = done.catch(() => {});
  return done;
}

// Requests `url` of the page at `page`, a POST if `body` is given. Returns the
// parsed body, or null after `say` showed what went wrong. The response is
// also dropped, with no message, if a newer request of its `kind` was sent
// meanwhile or the batch changed (see `show` in app.js), or if `fresh()` returns false.
const sent = {};
async function request(url, {body, kind, fresh = () => true, say = showMessage, page = here} = {}) {
  const asked = kind && (sent[kind] = (sent[kind] ?? 0) + 1);
  let response;
  try {
    response = body === undefined ? await get(url, page) : await post(url, body, page);
  } catch {
    say('The server does not answer, so this was not done. Try again when it is back.');
    return null;
  }
  if ((kind && sent[kind] !== asked) || !fresh()) return null;
  if (response.ok) return response.body;
  say(response.body?.message ?? `The server answered ${response.status}.`);
  return null;
}

// Posts an action to the batch shown now, even if the page shows another
// batch when the queue reaches it. Draws the state returned, or has `say`
// show what went wrong. Returns whether it was done, or null if the page
// shows another batch since.
function act(url, body = {}, say = showMessage) {
  const [page, at, title] = [here, changes, view.state?.title];
  // An error that arrives after a change of batch belongs to the batch
  // before: the page's message shows it, with the title of that batch.
  const said = (text) => (at === changes ? say(text) : showMessage(`${title}: ${text}`));
  return queued(() => perform(url, body, said, page, at));
}

// Posts an action to the batch `label`, whose page is not shown, after the
// actions sent before, then fetches the state of the batch shown, which shows
// what the action changed. Returns whether it was done.
function actOn(label, url, body, say = showMessage) {
  return queued(async () => {
    const done = await request(url, {body, say, page: batchUrl(label)});
    await refresh().catch(() => {});
    return done !== null;
  });
}

async function perform(url, body, say, page, at) {
  const state = await request(url, {body, say, page});
  if (at !== changes) return null;
  if (!state) {
    await refresh().catch(() => {});
    return false;
  }
  acted(state);
  return true;
}

// Saves a file of the batch shown. The request waits in the queue, so that
// the file includes the actions sent before, such as an edit at the blur
// that the click caused.
async function download(url, name, body) {
  const page = here;
  const file = await queued(() => request(url, {body, page}));
  if (file) save(file, name);
}

class Offline extends Error {}
class Unshown extends Error {}

// Fetches and draws the state of the batch shown. A state that arrives after
// a change of batch is dropped.
async function refresh() {
  const at = changes;
  const after = view.state ? {after: view.state.revision, start: view.state.start} : {};
  const response = await get(`state?${query(after)}`, here).catch(() => null);
  if (at !== changes) return;
  if (!response) throw new Offline('The server does not answer.');
  if (response.status === 204) return;
  if (!response.ok) {
    const message = response.body?.message ?? `The server answered ${response.status}.`;
    // 404: the batch was removed, such as on another page.
    throw view.state && response.status !== 404 ? new Offline(message) : new Unshown(message);
  }
  render(response.body);
}

const pageUrl = () => here;
const changeCount = () => changes;

// A change of batch: drops the answers to the requests sent before. Returns
// the new count of changes.
function changeBatch() {
  const at = ++changes;
  for (const kind in sent) sent[kind] += 1;
  return at;
}

function setPage(href) {
  here = href;
}

export {Offline, Unshown, connect, pageUrl, changeCount, changeBatch, setPage, queued, request, act, actOn, download, refresh};
