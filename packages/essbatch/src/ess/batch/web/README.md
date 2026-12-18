# The batch page

For a maintainer of `ess.batch.web`.
After reading you know which object holds which state, how a request reaches the batch layer, how the browser learns of changes, and what to keep in mind when you change the page.

`ess.batch.web` serves each batch of a workspace (`ess.batch.BatchManager`) as a web page at `/batches/<label>/`.
The launch page lists the workspaces of a root folder and serves the pages of each at `/workspaces/<name>/` ([The launch page](#the-launch-page)).
One Python process holds the workspaces, the batches and the server.
The browser holds only what it shows.
How to work with batches in code: [the batch guide](../../../../docs/batch.md).

## Running it

```sh
sh packages/essbatch/src/ess/batch/web/static/vendor.sh   # once: the page's libraries into static/vendor/ (needs npm)

python -m ess.batch.web.demo [FOLDER] --port 8000              # fake runs, fake I(Q) and subtraction, a SciCat in memory; needs essbatch[web]
python -m ess.batch.web ess.instruments.loki.app:LOKI ROOT --port 8000            # LoKI's I(Q) on the workspaces of ROOT; needs essinstruments[loki-app]
python -m ess.batch.web ess.instruments.loki.app:LOKI ROOT --scicat staging.ess   # also the raw datasets of SciCat staging; needs essbatch[scicat] too
python -m ess.instruments.loki.arrivals [FOLDER] --arrive 15    # LoKI's I(Q), samples arriving in a new folder
```

Each command lists its options with `--help`.
Open `http://localhost:8000/`.
`FOLDER` is a workspace folder (`ess.apps.folder`); without it, the demos create a temporary folder and print its path.
`ROOT` is a folder of workspace folders ([the batch guide](../../../../docs/batch.md), "Workspaces of a root folder").
Both `loki.arrivals` and the fake demo write the runs of the experiment in `ess.batch.demo_experiment`.
The fake demo makes three batches: "Runs", a row per run, which follows; "I(Q)", of each sample run and can run, whose row source reads "Runs"; and "Subtracted", of each sample run minus its can, whose row source reads "Runs" and "I(Q)".
With `--arrive` all three follow.

## The objects and their state

An arrow points from a caller to what it calls:

```mermaid
flowchart TD
    browser["browser: static/"]
    api["api.create_app: routes, the timer of Follow"]
    pages["Pages: the lock, the open pages, the listing of the files, making and removing batches, counts"]
    last_step["LastStep: the outcome of the last step of Follow"]
    page["Page, one per batch: the settings draft, submit errors, revision"]
    intake["Intake: row sources, Follow"]
    manager["BatchManager"]
    batch["Batch"]
    browser -->|HTTP| api
    api -->|"tick(), page(label), routes of the workspace"| pages
    api -->|routes of a batch| page
    pages --> intake
    pages --> manager
    pages --> last_step
    page --> pages
    page --> last_step
    page --> intake
    page --> manager
    page --> batch
    intake --> manager
    manager -->|one per label| batch
```

Each piece of state has one owner, and only the owner writes it:

| Owner | State | Lost when the server stops |
|---|---|---|
| the batch layer | batch tables, settings, headers, the batches that follow | no: in the definitions |
| `Pages` | the listing of the files (`SafeListing`) | yes |
| `LastStep` | the outcome of the last step of Follow | yes |
| `Page` | the settings draft (`Draft`), the submit errors of the last reduction, the revision, the plain outputs of each completed record | yes |
| the browser | view, tab, selection, filter, sort, plot axes, the view of the results | yes |

The server holds the settings draft: a partly filled field of the settings form cannot be sent to the browser and back (see `draft.py`).

## How a request reaches the batch layer

`Page` is the presenter of one batch: it has no HTTP, and `api.py` only maps routes to its methods.
The batch layer decides every rule of rows, settings, sources, reduction and Follow.
The web layer translates what the batch layer raises into a message for a person, and copies no rule.
Each action is one call of the batch layer:

```python
# api.py
@batch.post('/api/cells')
def edit(page: PageOfLabel, body: CellEdit) -> State:
    return page.edit(body)

# page.py: Page.edit, wrapped by @_action
with pages.lock:
    try:
        pages.check(label)          # NotFound (404) if the batch was removed
        page._fit()                 # rebuild the fields if the columns changed
        table = batch.table()       # a copy
        table.loc[keys, column] = value
        batch.set_table(table)      # the batch validates and writes to disk
    finally:
        page.revision += 1          # also when the action raises
    return page.state(notice)
```

A request returns what the page needs next:

| Request | Returns |
|---|---|
| an action on a batch | the `State` after it |
| a request that makes or removes a batch (`api/batches`, `api/exports`, `api/batch/remove`, `api/outputs/clear`) | `Made` or `Notice`, since the page without a batch has no `State` |
| a read (`api/plot`, `api/row`, `api/results.zip`, ...) | what it reads, also when it is a POST because the body is long |
| any request that fails | 422 `{message}` (`errors.Rejected`), or 404 for a label without a batch (`errors.NotFound`) |

How an exception becomes a message is in `errors.py`.
Code of the application, such as a row source, the file source or a view of the results, may raise anything: the page shows the message and keeps working.
A summary function (`App.summaries`) is the exception: what it raises fails every count with status 500, so the page shows no counts, placeholders or unmet needs until the function is fixed.

## Threads and the lock

FastAPI runs each route in a thread of its pool.
The app's lifespan runs one more thread, which calls `Pages.tick`, one step of Follow on each batch that follows, every `Pages.interval` seconds.
One reentrant lock, `Pages.lock`, serializes every request, every step of Follow and every count of rows.
Each public method of `Pages` and `Page` takes it.
`LastStep` is used only under it.
Once `Pages.close` has run, taking the lock raises `Rejected`, so that a request that waited for it submits nothing and writes nothing.

A step of Follow runs whether a page is open or not.
`Pages.tick` catches every exception, so that the timer never ends; the page of a batch whose step raised shows the error, and the next step tries again.

## How the browser learns of changes

There are no websockets.
Each action returns the new `State`, and the browser polls for changes that happen without an action, such as a reduction that finishes or a step of Follow.
URLs are relative to the page's own, `batches/<label>/`:

```mermaid
sequenceDiagram
    participant page as browser: server.js
    participant server as server: api
    page->>server: POST api/cells, an action, in the order of the queue
    server-->>page: the State after it, or 422 with a message
    loop 1 s after each answer
        page->>server: GET api/state?after=revision&start=start
        alt nothing changed since revision
            server-->>page: 204
        else
            server-->>page: the State
        end
    end
    loop 2 s after each answer, while the browser tab is visible
        page->>server: GET api/batches/counts
        server-->>page: the rows of each batch by status, or why they cannot be counted; summaries; placeholders; unmet needs
    end
    Note over page: a change of batch: pushState(batches/other/), the state dropped
    page->>server: GET batches/other/api/state, at once
    server-->>page: the State of the other batch
```

`Page.poll` compares a tuple of counters and values, `Page._live()`, with the tuple at the last revision:

```python
(batch.revision,              # the batch table and the template
 listing.cursor,              # the position in the workspace's records
 listing.revision,            # the files listed, and why they cannot be listed
 manager.revision,            # the headers of the batches, and so the list of batches and the network
 intake.following,            # the batches that follow
 last_step.token(label))      # what the page shows of the last step of Follow
```

It also reads the workspace's records changed since `listing.cursor`.
If anything changed, it lists the files again and increments `Page.revision`.
It also compares the revision of each home of a column shown (`Page._home_revisions()`, below); a change there increments `Page.revision` without listing the files, since an edit of a note changes no file.
No signal reports that a file arrived, so the listing is only refreshed at a poll, an action or a step of Follow.
`start` is new at each start of the server; a page that sees another `start` reloads.

A batch reads the batches chosen when it was made, and no others later, so the list of batches and the columns of the network change only with `manager.revision`: a batch made, removed or retitled.
The page without a batch polls no state; it reloads the list of batches with each count.

`Page.poll` watches one batch.
What changes with the rows of any batch comes with the count, `GET api/batches/counts` (`Pages.counts`), which reads every batch anyway: the rows of each batch by status, the summaries and the placeholders, which follow from the batch tables, and the unmet needs, which follow from the results that can be read.

`Pages.counts` reads the rows of a batch again (`Batch.shown`) only if one of these changed since the last count:

```python
(batch,                       # the Batch object; a batch removed and made again with its label is another one
 batch.revision,              # the batch table and the template
 client.changes().cursor,     # the records submitted, finished or cleared, of every batch
 listing.revision)            # the files listed, as for Page.poll
```

A file that arrives, disappears or is corrected changes `listing.revision` only at the next `Pages.list_again`, as for `Page.poll`.
Nothing lists the files again while only the counts are polled.
So a batch whose rows or settings have a problem is read again at every count: the problem may be a file that has not arrived, and the count shows the row as soon as it does.
The summaries, the placeholders and the unmet needs are computed again at every count.

## The browser

`static/` holds the page as ES modules, with no build step.
Each module starts with its rule; a module imports only modules below it in this list, and any module may import `view.js` and `dom.js`:

| Module | Rule |
|---|---|
| `app.js` | starts the page, changes the batch and the view shown, polls the state and the counts, shows the message, and hands each state to the regions; draws no region |
| `header.js` | the header: the link to the workspaces, the workspace, the texts and clicks of the network (drawn by `network.js`), the panel of the node selected, and "+ Export"; and the title of the browser tab |
| `rows.js` | the Rows view: the toolbar, the chips, the grid of rows and its footer, their dialogs, and the Files menu |
| `pane.js` | the right pane: its four tabs, each about the batch shown or the rows selected |
| `batches.js` | the Batches view: the list of batches, and the form "New batch"; and what the page says of a batch in several regions: where its rows come from, its unmet needs, its counts as pills |
| `view.js` | the state of the page that more than one module reads, what it stores per browser tab, and the URLs of the page; no element of the page |
| `server.js` | every request to the server: the order in which actions are sent, and which answers are dropped; no element of the page |
| `network.js` | the network of the header |
| `tables.js` | Tabulator grids |
| `form.js` | the settings form |
| `list.js` | rows of a list drawn as a table: a batch, a workspace, or a row of a row source; the fields Title and Description |
| `dom.js` | helpers that know the browser and nothing of batches: elements (`h`, `s`, `$`), `redraw`, menus, the calls of the API, files, the toast |

The four regions, `header.js` to `batches.js`, import nothing of `app.js`.
To change the batch or the view shown, or to show a message, a region calls the page object `{choose, show, showPage, say}`, which `app.js` hands to its `wire*` function once.
Each piece of state of the page has one owner, the module that writes it.
The exception is what is stored per batch (the tab, the filter, the selection, the active row, the sort, the view and the scales of a plot): `show` in `app.js` loads these from the storage when the batch changes, before anything stores them again, and after that only their owner writes them.
It is a variable of that module, unless another module reads it or it is stored per browser tab; then it is a field of `view` in `view.js`.
`render` in `app.js` tells each region whether a state is the first of a batch, and the region then drops what it holds of the batch before.

Each state that arrives, after an action or at a poll that finds a change, is drawn in every region; while rows run, that is once a second.
A region with elements that a person may focus, select or open first computes its *data*: a plain JSON value of everything it shows, computed without touching an element, such as `panelOf` in `header.js`.
It then draws through `redraw` of `dom.js`:

```js
redraw(el, data, draw);
// JSON of data equal to what redraw drew into el last: nothing happens
// otherwise: draw(el, data); if the focus was on an element in el with a
//   data-key, it moves to the element of that key that draw made
```

So a state that changes nothing that a region shows keeps the focus, an open menu and a text selection in the region, and a state that changes something keeps the focus on the element of the same key.
The rule that keeps this correct: `draw` shows nothing but `data`, and only `redraw` writes the children of `el`.
A handler that `draw` attaches may read the state when it runs.
A value that a region shows and leaves out of its data stays stale after a poll.
A link to a batch has the label of the batch as its key; two links to one batch in a region share it, and the focus goes to the first.

These parts keep their own protection, since a draw by `redraw` would lose it:

| Part | Protects | How |
|---|---|---|
| the pills (`drawNetwork`) | a double click, whose two clicks must reach one button | keeps the button of each pill by key |
| `markNetwork` | a click that selects a pill without drawing the network | sets classes and `aria-*` on the pills, no children |
| the chips | a click while the counts change | made once; each state sets their counts |
| the grid (`tables.js`) | an editor open in a cell, the scroll position | updates only the rows that changed |
| the plots | their zoom; one request per poll | `api/plot` is asked only when the rows or choices drawn change |
| the settings form (`form.js`) | a value typed and not sent yet | waits; returns the focus by `data-path` |

The launch page is `launch.html` with `launch.js`, which shares `list.js` and `dom.js`.

The grid of the rows shows the name of each row, a column per other note, a column per column shown from a batch read, then a column per parameter column.
A cell of a note or a parameter column is edited alike, with the editor of its field, and `api/cells` sets it.

A column shown (`State.shown`, `ess.batch.RowSource.shows`) holds a value of another batch, its home, such as the verdict of "Runs" on the page of "I(Q)".
Its header states the home after the title, `Verdict from Runs`, and it has the title, description and editor of the note there.
A cell shows the value of the rows of the home that the row links to, by the rule of the batch guide, "Showing a column of a batch read".
A cell linked to one row has that row's key (`ShownCell.home`): its edit is sent to `api/cells` of the home, with that key and the column there (`editHome` in `rows.js`, through `act` with the label of the home), and the page then polls its own state, which has changed, since `Page.poll` compares the revision of each home.
If the row is selected along with others, the page asks whether to write to that row only or to all of them, as for a column of the batch; selected rows whose cell is read-only are left out.
A column shown is not offered "Make this a setting", and the table file does not have it.
The field of a note is its field in the notes of the registered row source of the batch (`ess.batch.RowSource.notes`), with its title and editor: a `Literal` or an enum is a select of its values.
A note whose field holds no text, number, `bool`, enum or `Literal`, such as a file, is not edited.
A note of no such field, such as one of a table file, is a text.
A note is not part of a request, so its edit changes the status of no row.

The boxes at the left of the grid select rows, and one of the rows selected is active (the top comment of `tables.js` states the rules of a click).
The actions on rows (**Reduce selected**, **Remove selected**, **Clear outputs**) and a view that draws a curve per row use the rows selected.
The tab **Row** and a view of one row show the active row.
An edit of a cell in a row selected along with others asks whether to write the value to that row only or to every row selected (`editedRows` in `rows.js`).

A cell of a parameter column shows only what tells it from the other cells of its column; the header states the rest.
A run shows its number, `60303`, and an output shows the key of its row, `60303`, not `row 60303 of I(Q): IofQ (11:45)` (`ess.apps.listing.Listing.column_texts`).
An empty cell shows in grey the value it takes, the setting or the default, by the same rule.
The full label is the cell's tooltip and the `title` in the tab **Row**, and the editor lists the full labels.
While the cell holds a value, the list of a select starts with an entry that empties the cell, as deleting its text does: **(empty)**, or **(empty: X)** where the empty cell takes the value of full label X.
A value that is no longer an option, such as a verdict removed from a `Literal` or a run no longer listed, opens as its text, and the list still offers **(empty)**.

The settings form draws a list whose elements one input fills (numbers, files, results) as an input per element with a remove button, then **+ Add**.
A list of the values of an enum or a `Literal` is a box per value, and the boxes ticked are the list, in the order of the values.
While either list is unset, **None** makes it the empty list.
A list of groups is not edited on the page; the settings file holds it.
A picker of results that has none to offer names the workflows whose batches give one.
`vendor.sh` fetches Tabulator and Plotly into `static/vendor/`: the cartesian bundle of Plotly, which draws heatmaps.
`api/plot` answers Plotly figures (`plots.py`) with the kind of the view, such as `Image`, or the label and text of each value for a view of kind `Values`, which `#plot-values` lists.
`#plot` is a grid of a plot per figure, three in a row, fewer where a plot would be narrower than 200 px. A figure of `Images` has its label in `layout.meta.label`, which titles its plot. The page makes or removes plots to match the number of figures, and redraws a plot that stays with `Plotly.react`. A `ResizeObserver` resizes each plot when its box changes, as Plotly does at a change of the window only.
The axes of curves have the scales the view's author set, as the `type` of each axis of the figure. The toggles **log x** and **log y** show the scale in effect; a person's choice overrides the author's for that view of that batch. The figures of images keep their axes, and the page hides the toggles.

The header holds the link to the launch page (←), the workspace, the network of the batches (`static/network.js`), and the Files menu.
The workspace states its title (`State.workspace`), or the application in a workspace without a title, and below it its proposal (`State.proposal`, none in a local workspace) and a link to the Batches view: `Proposal 336349 · See all 5 batches ›`.
A click on it shows the Batches view, where the link reads `5 batches` and the workspace shows as pressed.
It is drawn as a stack of three pills of the network, since it stands for all the batches.
The browser tab shows the title of the workspace and the application, such as `Beamtime 42 · LoKI`, or the application alone in a workspace without a title.

The network draws each batch that can be loaded as a pill in the column of its workflow (`State.network.columns`); the export batches share the column after all others (`State.network.export_column`).
A column without a pill takes no room.
The server computes the columns of the workflows (`ess.batch.workflow_map.workflow_columns`), as `essbatch map` does:

```python
# links: a pair (producer, consumer) per batch read, then per edge of
# ess.spec.edges, between two workflows; a link that would close a cycle with
# the links before it is left out
column[w] = 0                                  # if no link reaches w
column[w] = max(column[p] + 1 for p -> w)      # otherwise
column[w] = 1 + max(every column)              # w is joined by no link
```

A batch read links the workflow of the batch read to the workflow of the batch that reads it.
These links follow from the batches made, not from the specs: a source does not name the spec of a batch that it reads, and whether it can read one depends on the columns of that batch's table.
Without them, the workflow of the batch of the runs would be joined by no link, and so last.

A line goes from each batch to each batch whose row source reads it (`BatchRow.upstream`), drawn as on a rail map:

- It leaves its pill on the right and enters the other pill on the left, so it needs no arrow head.
- Between two columns it runs up or down in the gutter; past a column it runs along a row without a pill there, or in the gap between two rows.
- The lines of one batch to the batches of one column share a track and split in the gutter before that column.
- In each gutter and on each track the lines of one batch share a lane, and the lanes are side by side in the order with the fewest crossings.
- Where lines of two batches cross, the one on top has a gap on each side; the lines of the chain are on top.

A pill has two lines.
The first states the title of its batch, its failed rows in red, and its count of rows.
The second states why the batch could not be counted, in red; else its summary (`App.summaries`), such as `runs 60301–60344`; else its counts in words, such as `7 done · 2 ready`, or `no rows`.
The pill of an export batch leaves out the title of its batch read, "Files export 2" for "I(Q): Files export 2", counts its rows done of all its rows, such as `3/9`, and names its batch read on the second line: `of I(Q)`.
A dashed pill such as "+ Subtract the can" is a placeholder of a batch not made yet, as `api/batches/counts` lists them (`Placeholder`).
Its second line, such as `after I(Q) 2`, and a dashed line name the batch that it would read, if any.
The placeholder "+ Export" comes after the batch shown, in the first row of pills of the column of the export batches, if **+ Export** offers a method (`State.export_methods`).

The *chain* of the batch shown holds the batches that it reads, directly or through others, the batch shown, and the path downstream (below); its lines have the accent colour.
In each column the batches of the chain come first, in list order.
The other batches start in the row of pills after the chain, by workflow, each workflow in list order; the placeholders come last.
The export batches follow "+ Export" by the row of the batch they read, then from right to left, so that their lines cross less.

Collapsed, the header is as tall as the rows of pills of the chain and half the gap below them, normally 56 px, and shows only them and the lines between them.
A line that a pill in its row would hide, such as the one from "Runs" to "Subtracted" past "I(Q)", runs in that half gap.
In a narrow window the network scrolls sideways, to the batch shown whenever it changes, the window narrows or the network collapses, and the Files menu stays.
Expanded, the header drops down over the page with every row of pills, without moving the page, and a panel under the left part of the header shows the pill selected.
The header is then at most the height of the window less 32 px, and the network and the panel scroll inside it.

| Click on | Collapsed | Expanded |
|---|---|---|
| the batch shown | Rows view: expands, selects it (caret ▾); Batches view: shows its rows | selects it; once selected, collapses (caret ▴) |
| another batch | shows its rows | selects it |
| "+ Export" | expands, selects it | selects it |
| a batch, double-click | — | collapses, shows its rows; the batch shown: stays expanded |
| outside the header | — | collapses |

Escape collapses the network, or first closes an open menu.
The panel of a batch states its title, workflow, "Rows from" as the list does, proposal, summary, the counts by status as the list shows them, and description.
**Show rows** shows the rows of the batch; it is disabled as "Shown" for the batch shown in the Rows view.
Show rows, a link to a batch in the panel, and a double click on a batch each collapse the network and show the rows of that batch.
The panel of the batch shown also has **+ Export** if it offers a method.
The panel of a placeholder states the row source and the batch that it would read.
The panel of a batch or of a placeholder also states the unmet needs of its workflow (below).
**New batch…** opens the form "New batch" of the Batches view with the workflow, the source and the batch read chosen, in a new entry of the history: Cancel and Back return to the view before.
**Make** replaces that entry with the new batch, so Back from the new batch also returns to the view before.
The panel of "+ Export" has **+ Export**.

The batches that a batch reads are those of `Intake.upstream`.
Levels order the batches that a batch reads, directly or through others: one that reads none of them is on the first level, any other one level after the last level of those that it reads.
A read that would close a cycle does not count.

A batch is *placed under* the batch that it reads on the last level, or under the first of them in the order of its reads if several are on that level.
A batch that reads no batch, or only removed ones, is placed under none.
In the demo, "I(Q)" is placed under "Runs", and "Subtracted", which reads both, under "I(Q)".
Of two batches that read each other, the first by label is placed under none.
The server computes where each batch is placed (`placement.placed_under`), and the list of batches and the chain follow it:

- The list holds each batch, then the batches placed under it, indented one step deeper, depth first. Batches placed under the same batch are in the order of their labels.
- Downstream, the chain holds a batch placed under the batch shown, a batch placed under that one, and so on, until a batch has none placed under it. Of several batches placed under one batch, the chain takes the one shown latest in this tab, else the first in the order of the list.

So a click on a batch of the chain changes which batch is shown and keeps the chain: from `Runs → I(Q) 2 → Subtracted 2`, a click on Runs keeps the three, and a click on I(Q) 2 returns to the start.
The page remembers, per tab and workspace in session storage, the last 50 batches shown, a batch with the batches that it is placed under, directly or through others; it forgets a removed batch.
An export batch is placed by the same rule, and comes first among the batches placed under its batch read.
It is no step of the chain downstream, since it is no alternative to the other batches placed under its batch read: the chain of an export batch ends with it.
A batch that reads the batch shown is not always in its chain downstream: a batch placed under another batch that it reads is in the chain of that one only, and "Rows from" names both.

A batch whose row source reads the files table states the proposal of the workspace, except the proposal `local` of a workspace without one, such as the demo's.
The Batches view uses the full width. The right pane and the Files menu belong to the batch and show in the Rows view only.
`/` shows the Batches view with a batch shown in the header: the batch that follows if only one does, else the first of the list (`Pages.home`). It redirects to the page of that batch with the query `view=batches`, which the page drops from the address; a link to the page of a batch shows the view last chosen. A workspace without a batch shows the page without a batch.
A click on a batch in the list shows its rows.
**+ Export** offers "Files on the server", and "SciCat" if the pages have a catalogue and no export batch of the batch shown exports to it; a choice makes the export batch (`api/exports`) and shows it.
An export batch whose settings are rejected, such as one to SciCat without a known PI, opens at the tab Settings.
In the list of batches, "Rows from" of an export batch states its method, such as "Files export of I(Q)".

The page of an export batch is the page of any batch, with the verb "Export": its button, its menu and its notices.
A row exported to SciCat has status `done` and is never exported again.
Before it exports to SciCat, the page asks: at the button, at each entry of its menu, and at Follow. A dataset cannot be removed from the page.
A plain output (`table.plain_outputs`), of text, a number, true or false, or a `ScalarVariable`, is a column after Status, on the page of any batch, such as `pid` or `folder` of an export: `Page` reads it once per completed record and holds it. The title of a column of `ScalarVariable` values has the unit they share.
For a spec without a view, the tab Result has the view "Outputs": the plain outputs of the active row, or of the newest, such as the files that an export wrote.
The menu Files has an entry "Download results as …" per format of the spec of the batch (`Pages.downloads`), none for an export batch: a zip of the results of the rows selected, else of every row with a result.

The list and the tab Batch show where the rows of a batch come from: its row source, and a link to each batch that the source reads, or "a removed batch".

The form "New batch" asks for the workflow first, and offers the row sources that fit the workflow chosen.
`api/sources` lists the workflows by row source; the choice without a row source lists every workflow.
Under the workflow chosen, the form states its unmet needs.
A batch made without a title has the title of its workflow: the page sends it, since the batch layer rejects an empty title.
The form offers, for each batch that the chosen source reads, the batches it can read as that, and says when there is none.
It offers to start with the settings of the batch shown if they fit the workflow chosen (`Batch.settings_unfit`): a workflow with the same parameters, of the same type at each setting, such as I(Q) of one run and of several.

An *unmet need* of a workflow is a parameter that it requires, that only a result fills, and that no batch can give yet (`WorkflowNode.unmet`).
A position inside a parameter, such as `samples[].transmission`, is not checked.
Parameters that the same workflows give share one line:

| Case | The line |
|---|---|
| no workflow gives it | "Masks: no workflow here gives it." |
| no batch of a workflow that gives it | "Masks: needs a batch of Pixel masks or Create mask." |
| no row of these batches has a result | "Masks: no row of Masks has a result yet." |

A batch in such a line links to its page.
The server decides which needs are unmet, from the state of each batch (`RowState.result_readable`), and sends them with each count (`BatchCounts.unmet`), so a line goes once a row of a batch has a result.

The document loads once.
A change of batch (a click on a batch, a new batch, a removal, Back and Forward) runs `show` in `app.js`: it records the URL with `history.pushState` (after a removal `replaceState`; at Back and Forward the browser changed it), drops the state, and polls the new batch at once.
`show` resolves after the first poll, to whether the state of the new batch is drawn: false after a later change of batch, without a batch, or when the server does not answer.
So its caller can act on that state, such as opening the tab Settings of a new export batch.
After the removal of an export batch the page shows the batch it read, if that is still listed, else the root.
`showPage` stores the view in the state of the entry of the history, so that Back after a click on a batch returns to the view left. A click on the batch shown adds an entry with the same URL.
The grids stay and receive the rows and columns of the new batch.
Two counters in `server.js` drop answers that arrive late: `changes` counts the changes of batch, and `sent[kind]` counts the requests of each kind, such as `api/plot`.

Every request that depends on the actions before it waits in one queue (`queued` in `server.js`), so that the server receives them in the order a person made them:

| In the queue | Why |
|---|---|
| each action of a batch (`act`), the removal of a batch, **Clear all outputs** | each changes what the next one reads |
| a file download (the batch table, the settings, the results) | it must include an edit that the click sent at the blur of its input |
| **Make** of a new batch | it may start with the settings that an **Apply** before it set |

The poll, the counts and the other reads (`api/sources`, `api/plot`, ...) are sent at once.
An action is sent to the batch that was shown when the person made it, also if another batch is shown when its turn comes.
Its answer is then dropped, and an error appears as the page's message with the title of its batch.

The browser stores in `sessionStorage`, so that a reload or a return to a batch shows the same: per workspace the view, the tab, the batches shown last (`recent`) and whether the network is expanded (`WORKSPACE` in `view.js`), per batch the filter, the selection, the active row, the sort, the view of the results, and the scales of the axes a person chose, by view (`BATCH`).

## Mounting under a prefix

The page requests `api/...` relative to its own URL, and `/` redirects by a relative URL, so a parent app can mount it under a prefix.
Starlette does not run the lifespan of a mounted app, and the lifespan owns the timer of Follow, so the parent runs it:

```python
batch = create_app(pages)
parent = FastAPI(lifespan=lambda _: batch.router.lifespan_context(batch))
parent.mount('/batch', batch)
```

A parent that mounts batch apps while it runs, as the launch app does, enters the lifespan of each when it mounts it and leaves it when it unmounts it.

## The launch page

`create_launch_app(Launcher(root, app, allowed=...))` serves at `/` the list of the workspaces of `root` and the form "New workspace".
The application (`ess.batch.App`) gives the bindings, the first batches and what the pages show; the server gives the file sources it allows (`ess.batch.file_sources`).
Once the launcher opened a workspace with `bound = app.bind(...)` and `bound.bindings`, `pages_of(app, client, definitions, header, bound)` makes its `Pages`.
So the launch page knows no instrument.
`python -m ess.batch.web MODULE:APP ROOT` serves it.
The header of each batch page links back to the launch page (`create_app(pages, home=...)`).

Opening a workspace, from a click in the list:

```mermaid
sequenceDiagram
    participant browser
    participant launch as launch app
    participant batch as batch app of NAME
    browser->>launch: POST api/workspaces/NAME/open
    launch->>launch: read workspace.json, open_workspace, pages_of, create_app(pages)
    launch->>batch: enter its lifespan: the timer of Follow starts
    launch->>launch: mount it at workspaces/NAME/
    launch-->>browser: Notice
    browser->>batch: GET workspaces/NAME/, and every request of its pages
```

| Request | What the launch app does |
|---|---|
| `GET api/workspaces` | lists the workspaces; a workspace that cannot be opened, or whose `workspace.json` cannot be read, with the reason |
| `POST api/workspaces` | makes a workspace (`ess.batch.create_workspace`) |
| `POST api/workspaces/NAME/open` | opens it, unless it is open |
| any request under `workspaces/NAME/` while it is not open | opens it, then redirects to the same URL (307); refused if it was closed |
| `POST api/workspaces/NAME/close` | closes it, see below; the page has no button for it |
| `POST api/workspaces/NAME/clear` | opens it unless it is open, then clears the outputs of all its records (`Pages.clear`) |
| `POST api/workspaces/NAME/remove` | closes it if it is open, then deletes the folder |

Close runs these steps, and stops at the first that fails:

1. Refuse while a record of the workspace is pending. Nothing has changed then.
2. Refuse every later request and step of Follow of its pages (`Pages.close`).
3. Unmount the batch app, and leave its lifespan: the timer of Follow ends.
4. Close the workspace: the client waits for its records and releases the folder.

Close is for whoever runs the server: it releases the folder, so that `essbatch` can work on it.
A person of the page has no use for it, so the page does not show it: `curl -X POST SERVER/api/workspaces/NAME/close`.
A closed workspace does not follow until it is opened again; then the batches that followed follow again, as after a stop and start of the server.
A batch page still open in a browser then gets an answer that the workspace is closed; a click in the list opens it again.

Remove of a workspace closes it as Close does if it is open, then deletes the folder with all its outputs (`ess.batch.remove_workspace`).
**Clear outputs** in the row of a workspace frees the disk space of its outputs and keeps the workspace, as **Clear all outputs** on its batch page does.
It does not open a workspace that is not open, so that one that cannot be opened, such as one of a file source this server does not allow, can be removed.
It refuses a folder that another process holds, such as one of `essbatch follow`, and a folder that is a symbolic link, before anything is closed.
The folder is renamed to a hidden name while it is held, then deleted, so a deletion that fails halfway leaves no workspace in the list.

A workspace stays open until it is closed or removed, or the server stops, so that its reductions and Follow go on while another is shown.
At the stop, the lifespan of the launch app closes every open workspace, steps 3 and 4 only: the stop waits for pending records.
A close that raises does not keep the others open; the stop raises what each raised, at the end.
Each open, close, clear and remove runs in the event loop under one `asyncio.Lock`, and the mounts change only there.
What blocks, opening a workspace, the end of the timer and the close of the client, runs in a thread.

## Limits

- One process holds the folder. `essbatch` opens it only while no server has it open: close it first (`POST api/workspaces/NAME/close`). What its commands write, such as the rows that `essbatch add` adds, the page shows when the server opens it next.
- A server logs in to SciCat once, when it starts. Once the login expires, the file source of a SciCat workspace raises, and its pages say so, until the server starts again.
- One `Batch` object per label. Another `Batch` of the page's label writes its whole batch table at each change, over that of the page.
- One user. Two open pages of one batch show and edit the same state.
- One lock for all pages. A request waits while a step of Follow runs on another batch.
- Each open page counts the rows every 2 s, under that lock. Each count copies every batch table and computes the summaries and the placeholders from them, so its cost grows with the rows of the workspace. After any record changed, as while rows are reduced, a count also reads the state of every row again, which costs several times more.
- A batch that cannot be shown, such as one whose table cannot be read, has no tab **Batch**, so the page cannot remove it. `essbatch remove` can, once the workspace is closed or the server is stopped.
- The confirmations are the browser's dialogs (`confirm`).

## Browser tests

```sh
cd packages/essbatch
python -m pytest tests/browser/             # in Chromium
python -m pytest tests/web_test.py           # the API, without a browser
```

The browser tests need Playwright, a Chromium (`playwright install chromium`, or `chromium` on the `PATH`), and the libraries of `vendor.sh`.
Without one of the three they skip; with the environment variable `CI` set they fail.
