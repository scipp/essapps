# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Fixtures and helpers of the browser tests of the batch page.

The tests need Playwright, a Chromium, and the page's libraries (see
``static/vendor.sh``). Without one of them the tests skip (the fixture ``browser``
checks), except where the environment variable ``CI`` is set (GitHub Actions sets it):
there they fail, so that a broken install step cannot turn them off.

The page draws what three kinds of request bring, each at its own time:

- the state of the batch shown (``poll`` in ``app.js``);
- the counts of the other batches (``countBatches`` in ``app.js``): their numbers in
  the list of batches and in the pills of the network, the placeholders and the
  unmet needs;
- the answer of a request that the page sends after it drew a state, such as
  ``api/row`` for the tab Row and ``api/plot`` for the curves.

On a busy machine these arrive in any order, and a change made on the server is on
the page only with the next of them. ``assert page.inner_text(...)`` reads once. So
a test waits for each value it reads, with the value in the selector::

    page.wait_for_selector('#tab-row .pill:text-is("settings changed")')

A wait for another element covers the read only if the same draw brings both. A test
that does not wait like this fails on some runs only.

The server runs in its own thread and holds ``Pages.lock`` for each request. A test
that adds or removes rows of a batch while a page is open holds it too
(``with pages.lock:``): a poll that reads the batch while its table is replaced
returns status 500.
"""

import os
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path
from typing import Any, NoReturn

import pytest
import scipp as sc
import uvicorn
from ess.batch import Batch, BatchManager, Intake
from ess.batch.web import Pages, create_app, demo, pages_of
from ess.batch.web.api import STATIC
from fastapi import FastAPI

from ess.apps import Client
from ess.apps.plotting import Curve, Curves, Image, Images, Marker, View

from .. import toys
from ..toys import FIND, PLAIN, READ_AGAIN, STAGED, Gate, Measure


def unavailable(reason: str) -> NoReturn:
    if os.environ.get('CI'):
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


def _points(*values: float) -> sc.DataArray:
    x = sc.arange('x', 1.0, len(values) + 1.0)
    return sc.DataArray(sc.array(dims=['x'], values=list(values)), coords={'x': x})


def total(outputs: toys.Outputs) -> Curve:
    return Curve(_points(1.0, 2.0), quantity='Total', xscale='log', yscale='log')


def by_label(outputs: toys.Outputs) -> Curves:
    return Curves(
        {'low': _points(1.0, 2.0), 'high': _points(3.0, 4.0)}, quantity='Total'
    )


def on_image(outputs: toys.Outputs) -> Image:
    data = sc.DataArray(
        sc.array(dims=['y', 'x'], values=[[1.0, 10.0], [100.0, 1000.0]]),
        coords={
            'x': sc.arange('x', 3.0, unit='m'),
            'y': sc.arange('y', 3.0, unit='m'),
        },
    )
    centre = Marker(sc.scalar(1.0, unit='m'), sc.scalar(1.0, unit='m'), 'Centre')
    return Image(data, quantity='Counts', markers=[centre], scale='log')


def by_bank(outputs: toys.Outputs) -> Images:
    image = on_image(outputs)
    return Images({'front': image, 'rear': image, 'left': image, 'right': image})


VIEWS = {
    STAGED.name: [
        View(title='Total', function=total, returns=Curve),
        View(title='By label', function=by_label, returns=Curves),
        View(title='Image', function=on_image, returns=Image),
        View(title='Banks', function=by_bank, returns=Images),
    ]
}


@pytest.fixture(scope='session')
def browser() -> Iterator[Any]:
    """One Chromium for all tests of a test process."""
    try:
        from playwright import sync_api
    except ImportError:
        unavailable('needs Playwright')
    if not (STATIC / 'vendor').is_dir():
        unavailable(f'needs the libraries of the page: sh {STATIC / "vendor.sh"}')
    with sync_api.sync_playwright() as playwright:
        bundled = playwright.chromium.executable_path
        chromium = bundled if Path(bundled).exists() else shutil.which('chromium')
        if chromium is None:
            unavailable('needs Chromium: playwright install chromium')
        browser = playwright.chromium.launch(executable_path=chromium)
        yield browser
        browser.close()


@pytest.fixture
def batch(manager: BatchManager, label: str) -> Batch:
    """The batch of ``label``, as the manager holds it."""
    return manager.batch(label)


@pytest.fixture
def pages(intake: Intake) -> Pages:
    """The pages, with a step of Follow every 0.2 s while a batch follows."""
    return Pages(intake, interval=0.2, views=VIEWS)


@pytest.fixture
def url(
    pages: Pages,
    label: str,
    batch: Batch,
    sample: Measure,
    gate: Gate,
    client: Client,
) -> Iterator[str]:
    """
    The URL of the page of ``label``. The gate opens at the end, so that a
    test that fails while it holds the gate closed does not stall the end of
    the server.
    """
    for run, name in enumerate(['water', 'sds', 'oil'], start=1):
        sample(run, name)
    batch.set_table(toys.rows(client))
    with serve(create_app(pages)) as root:
        try:
            yield f'{root}batches/{label}/'
        finally:
            gate.open()


START = 30
"""The seconds that a server may take to start."""


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    """The URL of ``app``, served in a thread until the test ends."""
    with socket.socket() as s:
        s.bind(('localhost', 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host='localhost', port=port, log_level='warning')
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + START
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            server.should_exit = True
            pytest.fail(f'the server did not start within {START} s', pytrace=False)
        time.sleep(0.01)
    yield f'http://localhost:{port}/'
    server.should_exit = True
    thread.join()


def watched(browser: Any) -> Any:
    """
    A new page that collects each error in the browser's console, and each
    exception, in ``page.errors``.
    """
    page = browser.new_page(viewport={'width': 1440, 'height': 900})
    errors: list[str] = []
    page.errors = errors
    page.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
    page.on('pageerror', lambda e: errors.append(str(e)))
    return page


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:
    """
    The page, loaded; a test fails on any error in the browser's console that
    it does not take from ``page.errors``.
    """
    page = watched(browser)
    page.goto(url)
    page.wait_for_selector('#rows .tabulator-row')
    yield page
    page.close()
    assert page.errors == []


def cell(page: Any, name: str, column: str) -> Any:
    row = page.locator('#rows .tabulator-row', has_text=name)
    return row.locator(f'.tabulator-cell[tabulator-field="cells.{column}.value"]')


def editor(page: Any) -> Any:
    return page.locator('#rows .tabulator-cell.tabulator-editing input')


def add_rows(page: Any, item: str) -> None:
    """Click ``item`` of the menu "Add rows" of the footer of the rows."""
    page.click('#add-menu .menu-button')
    page.click(item)


HOLD = """end => {
  window.held = [];
  const fetched = window.fetch;
  window.fetch = async (url, init) => {
    const response = await fetched(url, init);
    if (!new URL(url, location.href).pathname.endsWith(end)) return response;
    const copy = new Response(await response.blob(), response);
    return new Promise((release) => window.held.push(() => release(copy)));
  };
}"""


RELEASE = """async i => {
  window.held[i]();
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
}"""


def hold(page: Any, end: str) -> None:
    """
    Keep the answers of the requests whose path ends with ``end`` until released.

    ``'api/batch'`` keeps no answer of ``api/batches/counts``, which the page
    requests on a timer.
    """
    page.evaluate(HOLD, end)


def held(page: Any, n: int) -> None:
    """Wait until ``n`` answers are held."""
    page.wait_for_function(f'window.held.length === {n}')


def release(page: Any, i: int) -> None:
    """Give the page the ``i``-th held answer, and wait until it has handled it."""
    page.evaluate(RELEASE, i)


def select(page: Any, name: str) -> None:
    page.locator('#rows .tabulator-row', has_text=name).locator('input').click()


BINS = '#settings input[data-path=\'["binning","bins"]\']'
"""The input of the number of bins in the settings form."""


def stop(page: Any, part: str) -> list[Any]:
    """
    Keep each request to ``api/<part>`` from the server, as a slow network
    would, until :func:`send` lets it go: the list of those kept.
    """
    kept: list[Any] = []
    page.route(f'**/api/{part}', lambda route: kept.append(route))
    return kept


def send(page: Any, kept: list[Any]) -> None:
    """Let the first request kept by :func:`stop` go, once there is one."""
    while not kept:
        page.wait_for_timeout(10)
    kept.pop(0).continue_()


def pills(page: Any) -> list[str]:
    return page.evaluate(PILLS)


PILLS = """[...document.querySelectorAll('#rows .tabulator-row')].map(
  (r) => r.querySelector('.pill').textContent
)"""
"""The status of each row shown, from the top."""


def reduce_rows(page: Any, url: str, client: Client, *keys: str) -> None:
    """Reduce the rows of ``keys`` and wait until the page shows them done."""
    answer = page.request.post(
        f'{url}api/reduce', data={'which': 'selected', 'keys': keys}
    )
    assert answer.ok
    client.wait(client.records())
    page.wait_for_selector(f'.chip.st-done .n:text-is("{len(keys)}")')


STARTS = """part => {
  window.starts = [];
  const fetched = window.fetch;
  window.fetch = (url, init) => {
    if (String(url).includes(part)) window.starts.push(performance.now() / 1000);
    return fetched(url, init);
  };
}"""


def gaps(page: Any, part: str, n: int) -> list[float]:
    """
    The ``n`` gaps, in seconds, between the next ``n + 1`` requests whose URL
    contains ``part``, timed by the clock of the page.

    Assert a lower bound only: the page starts its timer after the answer before,
    and a timer never fires early, however busy the machine is. A number of
    requests in a time span of the test depends on the load.
    """
    page.evaluate(STARTS, part)
    page.wait_for_function(f'window.starts.length > {n}')
    starts = page.evaluate('window.starts')[: n + 1]
    return [later - sooner for sooner, later in pairwise(starts)]


def make_second(intake: Intake, *, follow: bool = False) -> str:
    """
    A second batch, ``other``, of the row ``2`` of the source, sds, with a
    thickness of 5; the batch ``scan`` has the same row, with no thickness.
    """
    return intake.create(
        STAGED.name,
        title='Other',
        description='The second series',
        source='pairs',
        choose=lambda given: given.loc[['2']].assign(thickness=5.0),
        label='other',
        follow=follow,
    ).label


@pytest.fixture
def second(intake: Intake, url: str) -> str:
    """The batch of :func:`make_second`, made after the page is served."""
    return make_second(intake)


KEEP = 'window.kept = true'
"""A mark that a load of the document forgets."""


KEPT = 'window.kept === true'


SHOWN = '#network .shown .net-title'
"""The title of the batch shown, in the network of the header."""


def to_batch(page: Any, title: str) -> None:
    """Show the rows of the batch of ``title`` by a click in the Batches view."""
    page.click('[data-view=batches]')
    page.click(f'#batches a:text-is("{title}")')
    page.wait_for_selector(f'{SHOWN}:has-text("{title}")')


def rows_view(page: Any) -> None:
    """Show the rows of the batch shown, by its row in the Batches view."""
    page.click('#batches tr[aria-current=page] td.n')
    page.wait_for_selector('#view-rows')


def shows(page: Any, title: str) -> None:
    """Wait until the page has drawn the first state of the batch of ``title``."""
    page.wait_for_selector(f'{SHOWN}:has-text("{title}")')
    page.wait_for_selector('body:not([inert])')


@pytest.fixture
def chain_pages(manager: BatchManager, sample: Measure) -> Pages:
    """
    The pages of an intake of ``READ_AGAIN`` with the batches Runs (``runs``)
    of a row per run, Again (``again``) of Runs, and Shifted (``shifted``) of
    Runs and Again.
    """
    sample(1, 'water')
    intake = Intake(manager, sources=READ_AGAIN)
    intake.create(FIND.name, title='Runs', source='runs', label='runs')
    again_of(intake, 'runs', 'again', 'Again')
    intake.create(
        PLAIN.name,
        title='Shifted',
        source='shifted',
        upstream={'runs': 'runs', 'find': 'again'},
        label='shifted',
    )
    return Pages(intake, interval=0.2)


def again_of(intake: Intake, before: str, label: str, title: str) -> None:
    """Make the batch ``label`` of the source ``again``, which reads ``before``."""
    intake.create(
        FIND.name, title=title, source='again', upstream={'before': before}, label=label
    )


@contextmanager
def chain_page(browser: Any, pages: Pages, label: str) -> Iterator[Any]:
    """
    The page of the batch ``label`` of ``pages``, with the counts of the other
    batches drawn. ``pages`` needs a second batch.
    """
    with serve(create_app(pages)) as root:
        page = watched(browser)
        page.goto(f'{root}batches/{label}/')
        page.wait_for_selector('#network .net-node.shown')
        # The first count can be drawn after the first state. It adds the number
        # of rows to the other pills, and the placeholders.
        counted = '#network .net-node:not(.shown, .placeholder) .n'
        page.wait_for_selector(counted, state='attached')
        yield page
        page.close()
    assert page.errors == []


SEEN = """nodes => nodes
  .filter((node) => getComputedStyle(node).visibility === 'visible')
  .toSorted((a, b) => a.offsetLeft - b.offsetLeft || a.offsetTop - b.offsetTop)
  .map((node) => node.querySelector('.net-title').textContent)"""


def seen(page: Any) -> list[str]:
    """
    The titles of the nodes that the network shows, by column from the left,
    each column from the top.
    """
    return page.eval_on_selector_all('#network .net-node', SEEN)


def pill(page: Any, title: str) -> Any:
    """The pill of the batch ``title`` in the network."""
    return page.locator(f'#network .net-node:has(.net-title:text-is("{title}"))')


def go_to(page: Any, title: str) -> None:
    """Click the pill of ``title`` and wait until its batch is shown."""
    pill(page, title).click()
    page.wait_for_selector(f'{SHOWN}:text-is("{title}")')


def expand(page: Any) -> None:
    """Expand the network by a click on the batch shown."""
    page.click('#network .net-node.shown')
    page.wait_for_selector('#network.expanded')


LISTED = """rows => rows.map((row) => [
  row.querySelector('a').textContent,
  getComputedStyle(row.cells[0]).paddingLeft,
])"""
"""The title of each row of a list, and the indent of its first cell."""


@pytest.fixture
def demo_page(browser: Any, tmp_path: Path) -> Iterator[Any]:
    """The Batches view of the demo's workspace, with its three first batches."""
    client, definitions, header, bound = demo.open_demo(tmp_path, samples=2)
    with client:
        pages = pages_of(demo.DEMO_APP, client, definitions, header, bound)
        with serve(create_app(pages)) as url:
            page = watched(browser)
            page.goto(url)
            page.click('[data-view=batches]')
            page.wait_for_selector('#batches tbody tr')
            yield page
            page.close()
    assert page.errors == []
