# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The batch page in Chromium: what requests alone cannot show, such as editing
by a click and a selection that stays put while the page polls.

The tests need Playwright, a Chromium, and the page's libraries (see
``static/vendor.sh``). They use the Chromium that ``playwright install chromium``
downloads, or else ``chromium`` on the ``PATH``. Without one of the three they
skip, except where the environment variable ``CI`` is set (GitHub Actions sets
it): there they fail, so that a broken install step cannot turn them off.
"""

import functools
import os
import shutil
import socket
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn

import pandas as pd
import pytest
import scipp as sc
import uvicorn
from ess.batch import (
    App,
    Batch,
    BatchManager,
    Header,
    Intake,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    workspaces,
)
from ess.batch.definition import TABLE
from ess.batch.export import exports_root
from ess.batch.web import (
    Launcher,
    Pages,
    create_app,
    create_launch_app,
    demo,
    pages_of,
)
from ess.batch.web.api import STATIC
from ess.batch.web.models import NewBatch
from fastapi import FastAPI

from ess.apps import Client
from ess.apps.plotting import Curve, Curves, Image, Images, Marker, View
from ess.apps.testing import FakeFiles

from . import toys
from .toys import (
    CHAINED,
    FIND,
    PLAIN,
    READ_AGAIN,
    SOURCES,
    STAGED,
    Gate,
    Measure,
    Refusing,
)


def unavailable(reason: str) -> NoReturn:
    if os.environ.get('CI'):
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason, allow_module_level=True)


try:
    from playwright import sync_api
except ImportError:
    unavailable('needs Playwright')
if not (STATIC / 'vendor').is_dir():
    unavailable(f'needs the libraries of the page: sh {STATIC / "vendor.sh"}')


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

PLOT = "document.querySelector('#plot .figure-plot')"
"""The first plot of the tab Result, in JavaScript."""


@pytest.fixture(scope='module')
def browser() -> Iterator[Any]:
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


TOP_ROW = """h => {
  const box = h.getBoundingClientRect();
  const at = document.elementFromPoint(box.left + 80, box.top + 1);
  const row = at.closest('.tabulator-row');
  const top = Math.round(row.getBoundingClientRect().top - box.top);
  return `${row.innerText} at ${top}`;
}"""
"""The row at the top of a table, and where its top is, given the table's holder."""


def editor(page: Any) -> Any:
    return page.locator('#rows .tabulator-cell.tabulator-editing input')


# The grid of rows


def test_a_click_on_a_cell_edits_it(page: Any, batch: Batch) -> None:
    cell(page, 'sds', 'thickness').click()
    editor(page).fill('2.5')
    editor(page).press('Enter')

    cell(page, 'sds', 'thickness').filter(has_text='2.5').wait_for()
    assert batch.table().at['2', 'thickness'] == 2.5


def test_an_editor_left_unchanged_writes_nothing_and_the_table_updates_after(
    page: Any, batch: Batch
) -> None:
    before = batch.table()
    cell(page, 'water', 'transmission').click()
    page.click('#title')
    cell(page, 'water', 'thickness').click()
    editor(page).press('Escape')
    unchanged = batch.table()

    toys.edit(batch, '3', thickness=7.0)

    page.wait_for_selector('#rows .tabulator-cell:has-text("7.0")')
    pd.testing.assert_frame_equal(unchanged, before)


def test_an_edit_in_a_row_checked_with_others_writes_each(
    page: Any, batch: Batch
) -> None:
    for name in ['water', 'oil']:
        row = page.locator('#rows .tabulator-row', has_text=name)
        row.locator('.tabulator-row-header input').click()

    cell(page, 'oil', 'thickness').click()
    editor(page).fill('4')
    editor(page).press('Enter')

    page.wait_for_selector('#toast:has-text("set on 2 rows")')
    thickness = batch.table()['thickness']
    assert (list(thickness[['1', '3']]), pd.isna(thickness['2'])) == ([4.0, 4.0], True)


def test_an_edit_of_a_note_in_a_row_checked_with_others_writes_each(
    page: Any, batch: Batch
) -> None:
    for name in ['water', 'oil']:
        select(page, name)

    cell(page, 'oil', 'run').click()
    editor(page).fill('9')
    editor(page).press('Enter')

    page.wait_for_selector('#toast:has-text("Run set on 2 rows")')
    assert list(batch.table()['run']) == [9, 2, 9]


def test_the_selection_and_the_plot_stay_put_while_rows_run(
    page: Any, client: Client, gate: Gate
) -> None:
    plots: list[str] = []
    page.on('request', lambda r: plots.append(r.url) if '/api/plot' in r.url else None)
    page.locator('#rows .tabulator-row', has_text='sds').locator('input').click()
    page.wait_for_timeout(300)
    gate.close()
    page.click('#reduce')
    page.wait_for_selector('#reduce.running')
    asked = len(plots)

    page.wait_for_timeout(2500)

    assert len(plots) == asked
    assert page.inner_text('#selection') == '1 selected'
    gate.open()
    client.wait(client.records())
    page.wait_for_selector('.chip.st-done')


def test_removing_the_row_whose_checkbox_has_the_focus_raises_no_error(
    page: Any, batch: Batch
) -> None:
    select(page, 'oil')

    batch.set_table(batch.table().drop(index=['3']))

    page.locator('#rows .tabulator-row', has_text='oil').wait_for(state='detached')
    assert page.errors == []


def add_rows(page: Any, item: str) -> None:
    """Click ``item`` of the menu "Add rows" of the footer of the rows."""
    page.click('#add-menu .menu-button')
    page.click(item)


def test_the_tabs_of_the_right_pane_are_in_the_order_of_the_work(page: Any) -> None:
    tabs = page.eval_on_selector_all(
        '.tabs [data-tab]', 'tabs => tabs.map((tab) => tab.dataset.tab)'
    )

    assert tabs == ['settings', 'result', 'row', 'batch']
    assert page.get_attribute('[data-tab=result]', 'aria-selected') == 'true'


def test_cancel_shows_only_while_rows_run(
    page: Any, client: Client, gate: Gate
) -> None:
    idle = page.is_hidden('#cancel')
    gate.close()
    page.click('#reduce')

    page.wait_for_selector('#cancel:visible')
    page.click('#cancel')

    page.wait_for_selector('#cancel', state='hidden')
    assert idle
    gate.open()
    client.wait(client.records())


def test_a_batch_of_a_source_adds_rows_by_a_menu(page: Any) -> None:
    alone = page.is_visible('#add-row')

    page.click('#add-menu .menu-button')

    items = page.locator('#add-menu .menu-items button').all_inner_texts()
    assert not alone
    assert items == ['Empty row…', 'From the source…', 'Replace changed rows…']
    assert [page.is_visible(f'#{i}') for i in ADD_ITEMS] == [True, True, True]


ADD_ITEMS = ['add-row', 'add-rows-open', 'replace-rows-open']


def test_a_batch_without_a_source_adds_a_row_by_one_button(page: Any) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.select_option('#new-source', label='none: no rows')
    page.fill('#new-title', 'Plain')
    page.click('#new-batch [type=submit]')
    page.wait_for_selector(f'{SHOWN}:has-text("Plain")')

    page.wait_for_selector('#add-row:visible:text-is("+ Add row")')
    assert page.is_hidden('#add-menu')
    page.click('#add-row')
    page.wait_for_selector('#add-form:visible')
    assert page.is_hidden('#add-row')


def test_the_menu_to_add_rows_gives_way_to_the_form_of_the_key_and_returns(
    page: Any,
) -> None:
    add_rows(page, '#add-row')
    page.wait_for_selector('#add-form:visible')
    closed = page.is_hidden('#add-menu')
    page.wait_for_timeout(1500)
    stays = page.is_hidden('#add-menu')

    page.keyboard.press('Escape')

    page.wait_for_selector('#add-menu .menu-button:visible')
    assert closed
    assert stays
    assert page.is_hidden('#add-menu .menu-items')


def test_escape_closes_the_menu_to_add_rows(page: Any) -> None:
    page.click('#add-menu .menu-button')
    page.wait_for_selector('#add-menu .menu-items:visible')

    page.keyboard.press('Escape')

    page.wait_for_selector('#add-menu .menu-items', state='hidden')


def test_the_footer_of_the_rows_fits_a_narrow_window_with_rows_selected(
    page: Any,
) -> None:
    page.set_viewport_size({'width': 1000, 'height': 800})
    select(page, 'sds')
    page.wait_for_selector('#remove:visible')

    wide, shown = page.eval_on_selector(
        '.table-foot', 'foot => [foot.scrollWidth, foot.clientWidth]'
    )

    assert wide <= shown


def test_the_button_to_list_the_files_again_has_its_label_beside_a_problem(
    page: Any, fake: FakeFiles
) -> None:
    named = page.get_attribute('#relist', 'aria-label')
    icon = page.is_hidden('#relist .label')

    with toys.unreachable(fake, 'list'):
        page.click('#relist')
        page.wait_for_selector('#files-problem:visible')
        labelled = page.is_visible('#relist .label')
    page.click('#relist')

    page.wait_for_selector('#relist .label', state='hidden')
    assert named == 'List files again'
    assert icon
    assert labelled


def test_the_headers_of_the_rows_show_whole_and_the_status_takes_a_pill(
    page: Any,
) -> None:
    titles = '#rows .tabulator-col-title'
    cut = page.eval_on_selector_all(
        titles, 'titles => titles.filter((t) => t.scrollWidth > t.clientWidth).length'
    )
    status = page.eval_on_selector(
        '#rows .tabulator-col[tabulator-field=status]', 'column => column.offsetWidth'
    )

    assert cut == 0
    assert status == 144


def test_the_headers_of_the_rows_show_whole_in_a_wider_font(
    browser: Any, url: str
) -> None:
    # The width of a title depends on the fonts of the machine: a letter
    # spacing stands for a wider font.
    page = watched(browser)
    page.add_init_script(
        "addEventListener('DOMContentLoaded', () => document.head.append("
        "Object.assign(document.createElement('style'),"
        " {textContent: '* { letter-spacing: 1.5px !important; }'})))"
    )
    page.goto(url)
    page.wait_for_selector('#rows .tabulator-row')

    cut = page.eval_on_selector_all(
        '#rows .tabulator-col-title',
        'titles => titles.filter((t) => t.scrollWidth > t.clientWidth).length',
    )
    page.close()

    assert cut == 0
    assert page.errors == []


def test_a_row_is_added_by_typing_its_name(page: Any, batch: Batch) -> None:
    add_rows(page, '#add-row')
    page.keyboard.type('blank')
    page.keyboard.press('Enter')

    page.wait_for_selector('#rows .tabulator-row:has-text("blank")')
    assert 'blank' in batch.table().index


def test_typing_in_a_run_cell_replaces_what_it_shows(page: Any, batch: Batch) -> None:
    cell(page, 'water', 'transmission').click()
    page.keyboard.type('1002')
    page.keyboard.press('Enter')

    cell(page, 'water', 'transmission').filter(has_text='1002').wait_for()
    table = batch.table()
    assert table.at['1', 'transmission'] == table.at['2', 'transmission']


def test_an_empty_run_cell_left_writes_nothing_and_tab_goes_on(
    page: Any, batch: Batch
) -> None:
    add_rows(page, '#add-row')
    page.keyboard.type('blank')
    page.keyboard.press('Enter')
    page.wait_for_selector('#rows .tabulator-row:has-text("blank")')

    cell(page, 'blank', 'transmission').click()
    page.click('#title')
    cell(page, 'blank', 'transmission').click()
    editor(page).press('Tab')

    focused = 'document.activeElement.closest(".tabulator-cell")'
    assert page.evaluate(f'{focused}.getAttribute("tabulator-field")') == (
        'cells.thickness.value'
    )
    editor(page).press('Escape')
    assert batch.table().loc['blank'].isna().all()


def test_an_option_clicked_in_an_empty_run_cell_is_written(
    page: Any, batch: Batch
) -> None:
    add_rows(page, '#add-row')
    page.keyboard.type('blank')
    page.keyboard.press('Enter')
    page.wait_for_selector('#rows .tabulator-row:has-text("blank")')

    cell(page, 'blank', 'transmission').click()
    page.locator('.choices [role=option]', has_text='run 1002').click()

    cell(page, 'blank', 'transmission').filter(has_text='1002').wait_for()
    table = batch.table()
    assert table.at['blank', 'transmission'] == table.at['2', 'transmission']


# Plots


ZOOMED = f'JSON.stringify({PLOT}?.layout.xaxis.range) === "[0.2,0.8]"'
"""Whether the first plot shows the zoom of ``zoom``, in JavaScript."""


def zoom(page: Any) -> None:
    page.evaluate(f"Plotly.relayout({PLOT}, {{'xaxis.range': [0.2, 0.8]}})")


def test_the_zoom_stays_with_a_new_selection_and_goes_with_the_view_scale_or_batch(
    second: str, page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg')
    zoom(page)

    select(page, 'sds')

    page.wait_for_function(f'{PLOT}?.data?.length === 1')
    assert page.evaluate(ZOOMED)
    page.select_option('#plot-view', 'By label')
    page.wait_for_function(f'!({ZOOMED})')
    zoom(page)
    page.click('[data-axis="y"]')
    page.wait_for_function(f'!({ZOOMED})')
    zoom(page)
    to_batch(page, 'Other')
    page.go_back()
    page.wait_for_function(f'{PLOT}?.data && !({ZOOMED})')


def test_a_view_chosen_draws_one_row_with_a_curve_per_label_and_stays_at_a_reload(
    page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg')

    page.select_option('#plot-view', 'By label')

    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.locator('#legend .name').all_inner_texts() == ['oil', 'low', 'high']
    assert page.inner_text('#plot-title') == 'Total of oil'
    page.reload()
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.input_value('#plot-view') == 'By label'


def test_the_choice_of_the_view_keeps_the_focus_and_its_value_while_rows_arrive(
    page: Any, batch: Batch, sample: Measure, client: Client
) -> None:
    page.select_option('#plot-view', 'By label')
    page.focus('#plot-view')

    sample(4, 'r4')
    batch.set_table(toys.rows(client))

    page.wait_for_selector('#rows .tabulator-row:has-text("r4")')
    assert page.evaluate('document.activeElement.id') == 'plot-view'
    assert page.input_value('#plot-view') == 'By label'


def test_the_choice_of_the_view_offers_the_views_of_the_batch_shown(
    page: Any, manager: BatchManager
) -> None:
    manager.create(PLAIN.name, title='Plain', label='plain')
    options = page.locator('#plot-view option')
    staged = options.all_inner_texts()

    to_batch(page, 'Plain')

    assert staged == ['Total', 'By label', 'Image', 'Banks']
    assert options.count() == 0


def test_a_toggle_of_a_scale_applies_to_the_view_shown_and_stays_at_a_reload(
    page: Any, client: Client
) -> None:
    def scales() -> list[tuple[str, str | None]]:
        return [
            (
                page.evaluate(f'{PLOT}.layout.{a}axis.type'),
                page.get_attribute(f'[data-axis="{a}"]', 'aria-pressed'),
            )
            for a in 'xy'
        ]

    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg')
    assert scales() == [('log', 'true'), ('log', 'true')]
    page.select_option('#plot-view', 'By label')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert scales() == [('linear', 'false'), ('linear', 'false')]

    page.click('[data-axis="y"]')

    page.wait_for_function(f"{PLOT}?.layout?.yaxis?.type === 'log'")
    assert scales() == [('linear', 'false'), ('log', 'true')]
    page.reload()
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert scales() == [('linear', 'false'), ('log', 'true')]
    page.select_option('#plot-view', 'Total')
    page.wait_for_function(f"!['low', undefined].includes({PLOT}?.data?.[0]?.name)")
    assert scales() == [('log', 'true'), ('log', 'true')]


def test_an_image_view_keeps_its_axes_and_hides_the_log_toggles(
    page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg')
    page.click('[data-axis="x"]')

    page.select_option('#plot-view', 'Image')

    page.wait_for_function(f"{PLOT}?.data?.[0]?.type === 'heatmap'")
    assert page.locator('.axes').is_hidden()
    assert page.locator('#legend .name').all_inner_texts() == ['oil', 'Centre']
    assert page.inner_text('#plot-title') == 'Counts of oil'
    xaxis = page.evaluate(f'{PLOT}.layout.xaxis')
    assert ('exponentformat' in xaxis, xaxis['title']['text']) == (False, 'x [m]')
    assert page.evaluate(f'{PLOT}.layout.yaxis.scaleanchor') == 'x'
    page.select_option('#plot-view', 'Total')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.type === 'scatter'")
    assert page.locator('.axes').is_visible()
    assert page.evaluate(f'{PLOT}.layout.xaxis.type') == 'linear'


def test_an_images_view_draws_a_titled_plot_per_image_and_a_curve_view_one(
    page: Any, client: Client
) -> None:
    page.set_viewport_size({'width': 1920, 'height': 1080})
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg')

    page.select_option('#plot-view', 'Banks')

    page.wait_for_function(
        "[...document.querySelectorAll('#plot .figure-plot')]"
        ".filter((p) => p.data?.[0].type === 'heatmap').length === 4"
    )
    assert page.locator('#plot .figure-title').all_inner_texts() == [
        'front',
        'rear',
        'left',
        'right',
    ]
    tops = page.eval_on_selector_all(
        '#plot .figure-plot', 'plots => plots.map(p => p.getBoundingClientRect().top)'
    )
    assert tops[0] == tops[1] == tops[2] < tops[3]  # three in a row
    assert page.locator('.axes').is_hidden()
    assert page.locator('#legend .name').all_inner_texts() == ['oil', 'Centre']
    assert page.inner_text('#plot-title') == 'Counts of oil'
    page.select_option('#plot-view', 'By label')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.locator('#plot .figure-plot').count() == 1
    assert page.locator('#plot .figure-title').is_hidden()
    page.click('[data-axis="y"]')
    page.wait_for_function(f"{PLOT}?.layout?.yaxis?.type === 'log'")


# Requests that fail


def test_an_edit_the_server_does_not_get_is_taken_back_and_said(
    page: Any, batch: Batch
) -> None:
    page.route('**/api/cells', lambda route: route.abort())
    cell(page, 'sds', 'thickness').click()
    editor(page).fill('2.5')
    editor(page).press('Enter')

    page.wait_for_selector('#message:has-text("The server does not answer")')
    assert cell(page, 'sds', 'thickness').inner_text() == '1.0'
    assert pd.isna(batch.table().at['2', 'thickness'])
    assert page.errors == ['Failed to load resource: net::ERR_FAILED']
    page.errors.clear()


HOLD = """part => {
  window.held = [];
  const fetched = window.fetch;
  window.fetch = async (url, init) => {
    const response = await fetched(url, init);
    if (!String(url).includes(part)) return response;
    const copy = new Response(await response.blob(), response);
    return new Promise((release) => window.held.push(() => release(copy)));
  };
}"""
RELEASE = """async i => {
  window.held[i]();
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
}"""


def hold(page: Any, part: str) -> None:
    """Keep the answers of the requests whose URL holds ``part`` until released."""
    page.evaluate(HOLD, part)


def held(page: Any, n: int) -> None:
    """Wait until ``n`` answers are held."""
    page.wait_for_function(f'window.held.length === {n}')


def release(page: Any, i: int) -> None:
    """Give the page the ``i``-th held answer, and wait until it has handled it."""
    page.evaluate(RELEASE, i)


def select(page: Any, name: str) -> None:
    page.locator('#rows .tabulator-row', has_text=name).locator('input').click()


def test_the_row_tab_does_not_show_a_row_after_a_second_is_selected(page: Any) -> None:
    page.click('[data-tab=row]')
    hold(page, 'api/row')
    select(page, 'water')
    held(page, 1)
    select(page, 'sds')

    release(page, 0)

    assert 'Select only one' in page.inner_text('#tab-row')


def test_a_request_the_server_does_not_answer_says_so_where_no_action_asked(
    page: Any,
) -> None:
    page.route('**/api/plot*', lambda route: route.abort())

    select(page, 'water')

    page.wait_for_selector('#message:has-text("The server does not answer")')
    assert page.errors == ['Failed to load resource: net::ERR_FAILED']
    page.errors.clear()


def test_a_request_the_server_fails_says_its_status_where_no_action_asked(
    page: Any,
) -> None:
    page.route('**/api/plot*', lambda route: route.fulfill(status=500))

    select(page, 'water')

    page.wait_for_selector('#message:has-text("The server answered 500.")')
    assert len(page.errors) == 1
    assert 'status of 500' in page.errors[0]
    page.errors.clear()


def test_a_poll_the_server_refuses_says_the_message_of_the_server(
    page: Any,
) -> None:
    # A 404, a batch that is gone, shows the list instead (see the tab "Batch").
    message = {'message': 'Cannot show scan: the table is half written.'}
    page.route('**/api/state*', lambda route: route.fulfill(status=422, json=message))

    page.wait_for_selector('#offline:has-text("the table is half written.")')
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


def test_the_page_loads_its_rows_under_a_path_prefix(
    browser: Any, pages: Pages, batch: Batch, sample: Measure, client: Client
) -> None:
    sample(1, 'water')
    batch.set_table(toys.rows(client))
    parent = FastAPI()
    parent.mount('/batch', create_app(pages))
    with serve(parent) as url:
        page = browser.new_page()
        errors: list[str] = []
        page.on(
            'console', lambda m: errors.append(m.text) if m.type == 'error' else None
        )
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(f'{url}batch/')

        page.wait_for_selector('#rows .tabulator-row:has-text("water")')
        page.close()
    assert errors == []


def test_a_plot_of_the_keys_of_ten_thousand_rows_is_answered(
    page: Any, url: str
) -> None:
    keys = [f'run-{n}' for n in range(10_000)]

    answer = page.request.post(f'{url}api/plot', data={'keys': keys})

    assert answer.ok


BINS = '#settings input[data-path=\'["binning","bins"]\']'
"""The input of the number of bins in the settings form."""


APPLY_FILL = (
    "getComputedStyle(document.querySelector('#settings-apply')).backgroundColor"
)


# Settings


def test_apply_stands_out_only_while_the_settings_form_holds_a_change(
    page: Any,
) -> None:
    page.click('[data-tab=settings]')
    idle = page.inner_text('#draft-state')
    plain = page.evaluate(APPLY_FILL)

    page.fill(BINS, '5')
    page.press(BINS, 'Tab')
    page.wait_for_selector('#draft.changed')
    filled = page.evaluate(APPLY_FILL)
    page.click('#settings-discard')
    page.wait_for_selector('#draft:not(.changed)')

    assert idle == 'No change to apply.'
    assert plain == 'rgb(255, 255, 255)'
    assert filled != plain
    assert page.is_enabled('#settings-apply')
    assert page.is_enabled('#settings-discard')


def test_a_setting_is_in_force_after_apply_and_discard_takes_a_change_back(
    page: Any, batch: Batch
) -> None:
    page.click('[data-tab=settings]')
    page.fill(BINS, '5')
    page.press(BINS, 'Tab')
    page.wait_for_selector('#draft.changed')
    said = page.inner_text('#draft-state')
    before = dict(batch.settings)

    page.click('#settings-apply')
    page.wait_for_selector('#draft:not(.changed)')
    applied = dict(batch.settings)
    page.fill(BINS, '7')
    page.press(BINS, 'Tab')
    page.wait_for_selector('#draft.changed')
    page.click('#settings-discard')
    page.wait_for_selector('#draft:not(.changed)')

    assert said == 'Changed, not applied yet.'
    assert before == {}
    assert applied['binning'] == {'bins': 5}
    assert page.input_value(BINS) == '5'
    assert batch.settings['binning'] == {'bins': 5}


def test_files_added_to_a_list_setting_are_applied_and_one_is_removed(
    browser: Any, pages: Pages, sample: Measure
) -> None:
    water, sds = sample(1, 'water'), sample(2, 'sds')
    series = pages.intake.manager.create(toys.SERIES.name, title='Series')
    picker = '#settings select[data-path=\'["runs",{}]\']'
    with serve(create_app(pages)) as root:
        page = watched(browser)
        page.goto(f'{root}batches/{series.label}/')
        page.click('[data-tab=settings]')
        for i, run in enumerate(['run 1 (sample)', 'run 2 (sample)']):
            page.get_by_role('button', name='Add to Runs').click()
            page.select_option(picker.format(i), label=run)
            checked = f'{picker.format(i)} option:checked:text-is("{run}")'
            page.wait_for_selector(checked, state='attached')
        page.click('#settings-apply')
        page.wait_for_selector('#draft:not(.changed)')
        both = series.settings['runs']
        page.get_by_role('button', name='Remove Runs 1').click()
        page.wait_for_selector(picker.format(1), state='detached')
        page.click('#settings-apply')
        page.wait_for_selector('#draft:not(.changed)')
        left = page.input_value(picker.format(0))
        page.close()

    assert both == [water, sds]
    assert (series.settings['runs'], left) == ([sds], 'run 2 (sample)')
    assert page.errors == []


def test_boxes_ticked_in_a_list_of_choices_are_applied_in_the_order_of_the_choices(
    browser: Any, pages: Pages, sample: Measure
) -> None:
    series = pages.intake.manager.create(toys.SERIES.name, title='Series')
    series.settings = {'runs': [sample(1, 'water')]}
    box = '#settings input[data-path=\'["parts","option:{}"]\']'
    with serve(create_app(pages)) as root:
        page = watched(browser)
        page.goto(f'{root}batches/{series.label}/')
        page.click('[data-tab=settings]')
        for part, ticked in [('front', False), ('middle', False), ('front', True)]:
            page.set_checked(box.format(part), ticked)
        page.wait_for_selector('#draft.changed')
        page.click('#settings-apply')
        page.wait_for_selector('#draft:not(.changed)')
        shown = {p: page.is_checked(box.format(p)) for p in ['front', 'middle', 'rear']}
        page.close()

    assert series.settings['parts'] == [1, 3]
    assert shown == {'front': True, 'middle': False, 'rear': True}
    assert page.errors == []


@pytest.fixture
def settings_changed(page: Any, url: str, client: Client) -> Any:
    """The page with rows ``1`` and ``2`` reduced, then the bins changed."""
    reduce_rows(page, url, client, '1', '2')
    page.click('[data-tab=settings]')
    page.fill(BINS, '5')
    page.press(BINS, 'Tab')
    page.click('#settings-apply')
    page.wait_for_selector('.chip.st-settings-changed .n:text-is("2")')
    return page


def test_rows_reduced_with_earlier_settings_read_settings_changed_with_what_changed(
    settings_changed: Any,
) -> None:
    page = settings_changed

    assert pills(page) == ['settings changed', 'settings changed', 'ready']
    assert page.inner_text('#rows .status .changed >> nth=0') == 'Binning changed'
    assert page.inner_text('#settings-changed-badge') == '2'
    assert page.is_visible('#settings-changed')
    assert page.inner_text('#settings-changed-state') == '2 rows with changed settings.'
    page.click('.chip.st-settings-changed')
    page.wait_for_function(f'{PILLS}.length === 2')
    assert pills(page) == ['settings changed', 'settings changed']


def test_the_reduce_menu_reduces_the_rows_of_earlier_settings(
    settings_changed: Any, client: Client, batch: Batch
) -> None:
    page = settings_changed
    page.on('dialog', lambda dialog: dialog.accept())

    page.click('#reduce-more')
    assert page.inner_text('#n-settings-changed') == '2'
    page.click('[data-reduce="settings changed"]')
    client.wait(client.records())

    page.wait_for_selector('.chip.st-done .n:text-is("2")')
    assert page.is_hidden('#settings-changed-badge')
    assert page.is_hidden('#settings-changed')
    assert {k: s.status for k, s in batch.state().items()} == {
        '1': 'done',
        '2': 'done',
        '3': 'ready',
    }


def test_reduce_them_again_in_the_settings_tab_reduces_the_rows_of_earlier_settings(
    settings_changed: Any, client: Client, batch: Batch
) -> None:
    page = settings_changed
    page.once('dialog', lambda dialog: dialog.accept())

    page.click('#reduce-settings-changed')
    client.wait(client.records())

    page.wait_for_selector('.chip.st-done .n:text-is("2")')
    assert page.is_hidden('#settings-changed')
    assert batch.state()['3'].status == 'ready'


def test_the_progress_strip_of_an_idle_reduce_button_has_no_width(
    settings_changed: Any,
) -> None:
    width = settings_changed.evaluate(
        "document.querySelector('#reduce .bar').getBoundingClientRect().width"
    )

    assert width == 0


def test_typing_in_the_settings_form_while_a_poll_arrives_sends_what_was_typed(
    page: Any, url: str
) -> None:
    sent: list[str] = []
    page.on(
        'request',
        lambda r: sent.append(r.post_data) if r.url.endswith('/api/settings') else None,
    )
    page.click('[data-tab=settings]')
    page.click(BINS)
    page.press(BINS, 'Control+a')
    page.keyboard.type('1')

    # Another page changes the form, which the next poll of this one brings.
    choose = {'path': ['offset'], 'op': 'choose', 'value': 'Given'}
    assert page.request.post(f'{url}api/settings', data=choose).ok
    page.wait_for_selector('#draft.changed')
    page.keyboard.type('2')
    with page.expect_response('**/api/settings'):
        page.keyboard.press('Tab')

    assert sent == ['{"path":["binning","bins"],"op":"set","value":12}']
    page.wait_for_selector('#settings input[data-path=\'["offset","value"]\']')
    assert page.input_value(BINS) == '12'


def test_a_value_typed_and_apply_clicked_at_once_are_applied_with_one_click(
    page: Any, batch: Batch
) -> None:
    page.click('[data-tab=settings]')
    page.click(BINS)
    page.keyboard.press('Control+a')
    page.keyboard.type('5')

    page.click('#settings-apply')

    page.wait_for_selector('#toast:has-text("Applied the settings.")')
    page.wait_for_selector('#draft:not(.changed)')
    assert batch.settings['binning'] == {'bins': 5}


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


def test_a_file_asked_for_after_an_edit_has_the_edit(page: Any) -> None:
    kept = stop(page, 'cells')
    cell(page, 'sds', 'thickness').click()
    editor(page).fill('2.5')

    with page.expect_download() as saved:
        page.click('#files .menu-button')
        page.click('[data-file="table.csv"]')
        send(page, kept)

    assert '2.5' in Path(saved.value.path()).read_text()


def test_escape_after_a_value_sent_puts_that_value_back_and_sends_nothing(
    page: Any,
) -> None:
    sent: list[str] = []
    page.on(
        'request',
        lambda r: sent.append(r.post_data) if r.url.endswith('/api/settings') else None,
    )
    page.click('[data-tab=settings]')
    page.click(BINS)
    page.keyboard.press('Control+a')
    page.keyboard.type('7')
    with page.expect_response('**/api/settings'):
        page.keyboard.press('Enter')

    page.keyboard.press('Control+a')
    page.keyboard.type('6')
    page.keyboard.press('Escape')
    # Actions are sent in order, so an edit at the blur would come before this.
    with page.expect_response('**/api/relist'):
        page.click('#relist')

    assert sent == ['{"path":["binning","bins"],"op":"set","value":7}']
    assert page.input_value(BINS) == '7'


def test_a_form_that_arrives_while_the_focus_rests_in_an_input_is_drawn(
    page: Any, url: str
) -> None:
    page.click('[data-tab=settings]')
    page.click(BINS)

    edit = {'path': ['binning', 'bins'], 'op': 'set', 'value': 4}
    assert page.request.post(f'{url}api/settings', data=edit).ok

    page.wait_for_function(
        f'document.querySelector({BINS!r}).value === "4"', polling=100
    )
    assert page.evaluate('document.activeElement.dataset.path') == (
        '["binning","bins"]'
    )


@pytest.fixture
def holder(page: Any, batch: Batch, sample: Measure, client: Client) -> Any:
    """The holder of the rows of the page, with more rows than it shows."""
    for run in range(4, 60):
        sample(run, f'r{run}')
    batch.set_table(toys.rows(client))
    page.wait_for_selector('#network .shown .n:text-is("59")')
    return page.locator('#rows .tabulator-tableholder')


# Scroll and focus while the page polls


def test_the_scroll_position_stays_when_a_row_arrives(
    holder: Any, page: Any, batch: Batch, sample: Measure, client: Client
) -> None:
    holder.evaluate('h => { h.scrollTop = h.scrollHeight / 2; }')
    top = holder.evaluate(TOP_ROW)
    height = holder.evaluate('h => h.scrollHeight')

    sample(60, 'r60')
    batch.set_table(toys.rows(client))

    page.wait_for_function(
        f'h => h.scrollHeight > {height}', arg=holder.element_handle()
    )
    assert top.startswith('r')
    assert holder.evaluate(TOP_ROW) == top


def test_a_click_on_a_row_mostly_shown_at_the_bottom_does_not_scroll(
    holder: Any, page: Any
) -> None:
    name = holder.evaluate("""h => {
      const bottom = h.getBoundingClientRect().bottom;
      const row = [...h.querySelectorAll('.tabulator-row')]
        .find((r) => r.getBoundingClientRect().bottom > bottom);
      const hidden = row.getBoundingClientRect().bottom - bottom;
      h.scrollTop += hidden - 0.2 * row.offsetHeight;
      return row.querySelector('[tabulator-field=name]').textContent;
    }""")
    top = holder.evaluate(TOP_ROW)
    # A click by position: the click of a locator scrolls its cell into view.
    box = cell(page, name, 'thickness').bounding_box()
    page.mouse.click(box['x'] + 10, box['y'] + 5)

    editor(page).wait_for()
    assert holder.evaluate(TOP_ROW) == top


@pytest.fixture
def following(browser: Any, pages: Pages, intake: Intake) -> Iterator[Any]:
    """The page of the batch ``scan`` with no rows yet, made to follow."""
    toys.from_pairs(intake, STAGED.name, title='Scan', label='scan', follow=True)
    with serve(create_app(pages)) as url:
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_selector('#stop-follow:not([hidden])')
        yield page
        page.close()
    assert errors == []


# Follow


def test_while_a_batch_follows_rows_appear_and_are_reduced_without_a_click(
    following: Any, sample: Measure
) -> None:
    for run, name in enumerate(['water', 'sds'], start=1):
        sample(run, name)

    following.wait_for_selector('#rows .tabulator-row:has-text("sds")')
    following.wait_for_selector('.chip.st-done .n:text-is("2")')
    assert following.inner_text('#follow-status') == 'Following, every 0.2 s'


def test_stop_following_asks_once_and_follow_asks_and_follows_again(
    following: Any, intake: Intake
) -> None:
    asked: list[str] = []

    def answer(dialog: Any) -> None:
        asked.append(dialog.message)
        dialog.accept() if len(asked) > 1 else dialog.dismiss()

    following.on('dialog', answer)
    following.click('#stop-follow')
    assert intake.following == ('scan',)

    following.click('#stop-follow')

    following.wait_for_selector('#follow:not([hidden])')
    assert following.is_hidden('#stop-follow')
    assert following.is_hidden('#follow-status')
    assert intake.following == ()
    assert 'follows again' in asked[0]
    assert 'Add rows from the source' in asked[0]

    following.click('#follow')

    following.wait_for_selector('#stop-follow:not([hidden])')
    assert following.is_hidden('#follow')
    assert intake.following == ('scan',)
    assert asked[2].startswith('Follow? Every 0.2 s,')


def test_a_batch_that_does_not_follow_offers_follow_and_no_stop(
    page: Any, intake: Intake, pages: Pages
) -> None:
    # Under the lock, as the pages make a batch, so that a step of Follow does
    # not read the batches while it is made.
    with pages.lock:
        toys.from_pairs(intake, STAGED.name, title='Other', follow=True)

    page.click('[data-view=batches]')

    listed = page.locator('#batches tbody tr', has_text='Other')
    listed.locator('.follows:text-is("follows")').wait_for()
    rows_view(page)
    assert page.is_hidden('#stop-follow')
    assert page.is_hidden('#follow-status')
    assert page.is_visible('#follow')


HTML = '<img src=x onerror="window.__xss = 1">'


def test_html_in_the_name_of_a_row_shows_as_text_in_its_tooltip(page: Any) -> None:
    add_rows(page, '#add-row')
    page.keyboard.type(HTML)
    page.keyboard.press('Enter')
    name = page.locator('#rows .tabulator-cell[tabulator-field=name]', has_text='<img')

    name.hover()

    page.wait_for_selector('.tabulator-tooltip')
    assert page.inner_text('.tabulator-tooltip') == HTML
    assert page.locator('.tabulator-tooltip img').count() == 0


def test_html_in_a_cell_shows_as_text_in_its_tooltip(page: Any, batch: Batch) -> None:
    toys.edit(batch, '1', sample=HTML)
    shown = cell(page, 'water', 'sample')
    shown.locator('.text', has_text='<img').wait_for()

    shown.hover()

    page.wait_for_selector('.tabulator-tooltip')
    assert HTML in page.inner_text('.tabulator-tooltip')
    assert page.locator('.tabulator-tooltip img').count() == 0


def test_html_in_the_header_of_a_table_file_shows_as_text_in_the_title_of_its_column(
    demo_page: Any,
) -> None:
    table = f'key,{HTML}\n1,a\n'
    made = demo_page.request.post(
        f'{demo_page.url}api/batches/table',
        params={'title': 'Table', 'spec': 'demo-iofq', 'name': 'table.csv'},
        data=table,
        headers={'Content-Type': 'application/octet-stream'},
    )
    assert made.ok

    demo_page.reload()
    demo_page.click('[data-view=batches]')
    demo_page.click('#batches td:first-child a:text-is("Table")')

    demo_page.locator('#rows .tabulator-col-title', has_text='<img').wait_for()
    assert demo_page.locator('#rows .tabulator-col-title img').count() == 0
    assert demo_page.evaluate('window.__xss') is None


def test_a_run_that_arrives_can_be_chosen_in_a_cell(page: Any, sample: Measure) -> None:
    sample(4, 'ice')
    page.click('#relist')
    page.wait_for_selector('#toast:has-text("Listed the files again.")')

    cell(page, 'water', 'transmission').click()

    page.wait_for_selector('.choices li:has-text("run 1004")')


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


def test_a_row_that_changes_is_filtered_out_again(
    page: Any, url: str, client: Client
) -> None:
    page.click('.chip.st-ready')
    assert pills(page) == ['ready'] * 3

    reduce_rows(page, url, client, '2')

    page.wait_for_function(f'{PILLS}.length === 2')
    assert pills(page) == ['ready'] * 2


def test_a_row_that_changes_moves_to_where_the_sort_puts_it(
    page: Any, url: str, client: Client
) -> None:
    page.click('#rows .tabulator-col[tabulator-field=status]')
    assert pills(page) == ['ready'] * 3

    reduce_rows(page, url, client, '1')

    page.wait_for_function(f'{PILLS}[2] === "done"')
    assert pills(page) == ['ready', 'ready', 'done']


def active(page: Any) -> str:
    """The tag and the class of the element that has the keyboard focus."""
    return page.evaluate(
        '`${document.activeElement.tagName}.${document.activeElement.className}`'
    )


def test_a_chip_of_the_filter_keeps_the_focus_when_the_state_changes(
    page: Any, url: str, client: Client
) -> None:
    page.focus('.chip.st-ready')

    reduce_rows(page, url, client, '2')

    assert active(page) == 'BUTTON.chip st-ready'


def test_a_button_of_the_row_tab_keeps_the_focus_when_the_row_changes(
    page: Any, url: str, client: Client
) -> None:
    reduce_rows(page, url, client, '1')
    change = {'path': ['binning', 'bins'], 'op': 'set', 'value': 5}
    assert page.request.post(f'{url}api/settings', data=change).ok
    assert page.request.post(f'{url}api/settings/apply').ok
    page.click('[data-tab=row]')
    select(page, 'water')
    button = page.locator('#tab-row button', has_text='Put these settings')
    button.focus()
    assert active(page) == 'BUTTON.'

    edit = {'keys': ['1'], 'column': 'thickness', 'value': 9.0}
    assert page.request.post(f'{url}api/cells', data=edit).ok

    page.wait_for_function(
        "document.querySelector('#tab-row dl').innerText.includes('9.0')"
        " && document.activeElement.textContent.startsWith('Put these settings')"
    )


def test_the_row_tab_states_the_status_and_the_record_that_a_poll_brings(
    page: Any, url: str, client: Client
) -> None:
    page.click('[data-tab=row]')
    select(page, 'water')
    page.wait_for_selector('#tab-row .hint:text-is("Not reduced yet.")')

    reduce_rows(page, url, client, '1')
    page.wait_for_selector('#tab-row h3:has-text("Reduced on")')
    change = {'path': ['binning', 'bins'], 'op': 'set', 'value': 5}
    assert page.request.post(f'{url}api/settings', data=change).ok
    assert page.request.post(f'{url}api/settings/apply').ok

    page.wait_for_selector('#tab-row .differs')
    assert page.inner_text('#tab-row .row-head .pill') == 'settings changed'
    assert page.inner_text('#tab-row .differs').endswith(' in Binning.')


# The list of batches


def test_the_rows_are_counted_every_two_seconds_in_each_view(
    page: Any, batch: Batch, client: Client
) -> None:
    batch.set_table(batch.table().drop(index=['3']))
    page.click('[data-view=batches]')
    page.wait_for_selector('#batches .pill.st-ready:text-is("2 ready")')

    client.wait(batch.reduce(['1']))

    page.wait_for_selector('#batches .pill.st-done:text-is("1 done")', timeout=5000)
    rows_view(page)
    assert asked(page, '/api/batches/counts', seconds=2.5) == 1


def test_a_count_that_fails_says_why_in_the_batches_view_and_shows_no_counts(
    page: Any, second: str
) -> None:
    page.click('[data-view=batches]')
    other = '#batches tr:not([aria-current]) .pill'
    page.wait_for_selector(other)

    refused = {'message': 'Cannot count.'}
    page.route('**/api/batches/counts', lambda r: r.fulfill(status=422, json=refused))

    page.wait_for_selector('#message:has-text("Cannot count.")')
    page.wait_for_selector(other, state='detached')
    assert page.is_visible('#message')
    assert page.locator('#batches tr[aria-current] .pill').count() > 0
    page.unroute('**/api/batches/counts')
    page.wait_for_selector(other)
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


def test_the_pill_of_the_batch_shown_states_its_count_before_the_first_count(
    browser: Any, url: str
) -> None:
    page = watched(browser)
    stop(page, 'batches/counts')
    page.goto(url)

    page.wait_for_selector('#network .shown .n:text-is("3")')
    page.close()


def test_a_batch_that_could_not_be_counted_shows_why_in_its_row(page: Any) -> None:
    counted = {
        'rows': {},
        'failed': {'scan': 'half written'},
        'summaries': {},
        'placeholders': [],
        'unmet': {},
    }
    page.route('**/api/batches/counts', lambda r: r.fulfill(json=counted))

    page.click('[data-view=batches]')

    page.wait_for_selector('#batches td.bad:text-is("half written")')


def test_a_count_that_fails_outside_the_batches_view_shows_no_message(
    page: Any,
) -> None:
    refused = {'message': 'Cannot count.'}
    page.route('**/api/batches/counts', lambda r: r.fulfill(status=422, json=refused))

    assert asked(page, '/api/batches/counts', seconds=2.5) >= 1

    assert page.is_hidden('#message')
    page.unroute('**/api/batches/counts')
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


def counted(page: Any, rows: dict[str, dict[str, int]], **summaries: str) -> None:
    """Answer each count of ``page`` with ``rows`` and ``summaries`` by label."""
    answer = {
        'rows': rows,
        'failed': {},
        'summaries': summaries,
        'placeholders': [],
        'unmet': {},
    }
    page.route('**/api/batches/counts', lambda r: r.fulfill(json=answer))


def test_a_pill_states_failed_rows_before_its_count_also_with_a_summary(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        counted(page, {'runs': {'done': 20, 'failed': 1}}, runs='runs 1 to 3')

        runs = pill(page, 'Runs')
        runs.locator('.failed').wait_for()

        line = runs.locator('.net-line > *').all_inner_texts()
        detail = runs.locator('.net-detail').inner_text()
    assert line == ['Runs', '1 failed', '21', '']
    assert detail == 'runs 1 to 3'


def test_a_pill_without_a_summary_states_its_counts_in_words_else_no_rows(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        counted(page, {'runs': {}, 'shifted': {'ready': 2, 'done': 1}})

        details = pill(page, 'Shifted').locator(
            '.net-detail:text-is("2 ready · 1 done")'
        )
        details.wait_for()

        assert pill(page, 'Runs').locator('.net-detail').inner_text() == 'no rows'


# A change of batch


def asked(page: Any, part: str, seconds: float) -> int:
    """The number of requests whose URL holds ``part`` in the next ``seconds``."""
    urls: list[str] = []

    def heard(request: Any) -> None:
        if part in request.url:
            urls.append(request.url)

    page.on('request', heard)
    page.wait_for_timeout(seconds * 1000)
    page.remove_listener('request', heard)
    return len(urls)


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


def test_a_click_on_a_title_shows_its_batch_in_place_in_the_rows_view(
    page: Any, intake: Intake
) -> None:
    second = make_second(intake, follow=True)
    page.evaluate(KEEP)
    page.click('[data-tab=settings]')
    page.click('[data-view=batches]')
    listed = page.locator('#batches tbody tr', has_text='Other')
    listed.locator('.follows:text-is("follows")').wait_for()
    assert 'The second series' in listed.inner_text()
    assert page.inner_text('#batches tr[aria-current=page] a') == 'Scan'

    page.click('#batches a:text-is("Other")')

    shows(page, 'Other')
    assert page.url.endswith(f'/batches/{second}/')
    assert page.evaluate(KEPT)
    assert page.is_visible('#view-rows')
    assert page.get_attribute('[data-tab=settings]', 'aria-selected') == 'true'
    assert page.locator('#rows .tabulator-row').count() == 1
    assert cell(page, 'sds', 'thickness').inner_text() == '5.0'


def test_a_click_on_the_row_of_a_batch_opens_its_rows(second: str, page: Any) -> None:
    page.evaluate(KEEP)
    page.click('[data-view=batches]')

    page.click('#batches tr:has-text("Other") td.n')

    shows(page, 'Other')
    assert page.is_visible('#view-rows')
    assert page.url.endswith(f'/batches/{second}/')
    assert page.evaluate(KEPT)
    page.click('[data-view=batches]')
    assert page.inner_text('#batches tr[aria-current=page] a') == 'Other'


def test_a_click_on_the_batch_shown_opens_its_rows_and_back_returns_to_the_list(
    second: str, page: Any
) -> None:
    page.click('[data-view=batches]')

    page.click('#batches tr:has-text("Scan") td.n')

    page.wait_for_selector('#view-rows')
    page.go_back()
    page.wait_for_selector('#view-batches')
    assert page.url.endswith('/batches/scan/')
    page.go_forward()
    page.wait_for_selector('#view-rows')


def test_the_browser_tab_names_the_workspace_and_the_batches_view_has_it_as_heading(
    browser: Any, chain_pages: Pages
) -> None:
    named = Pages(
        chain_pages.intake, interval=0.2, title='Toy', workspace='Beamtime 42'
    )

    with chain_page(browser, named, 'again') as page:
        tab = page.title()
        page.click('[data-view=batches]')

        assert page.inner_text('#view-batches h2') == 'Beamtime 42'
        assert page.title() == tab == 'Beamtime 42 · Toy'


def test_the_page_without_a_batch_names_the_workspace(
    browser: Any, intake: Intake
) -> None:
    named = Pages(intake, interval=0.2, title='Toy', workspace='Beamtime 42')

    with serve(create_app(named)) as url:
        page = watched(browser)
        page.goto(url)
        page.wait_for_selector('#new-batch:not([hidden])')

        assert page.inner_text('#view-batches h2') == 'Beamtime 42'
        assert page.title() == 'Beamtime 42 · Toy'
        page.close()
    assert page.errors == []


def test_the_batches_view_hides_the_pane_and_the_files_menu_of_the_batch(
    page: Any,
) -> None:
    assert page.is_visible('.right')
    assert page.is_visible('#files')

    page.click('[data-view=batches]')

    assert page.is_hidden('.right')
    assert page.is_hidden('#files')
    width = page.evaluate("document.querySelector('main').clientWidth")
    assert page.locator('#view-batches').bounding_box()['width'] > 0.9 * width
    rows_view(page)
    assert page.is_visible('.right')
    assert page.is_visible('#files')


def test_the_header_names_the_application_then_the_batch_shown_with_its_rows(
    demo_page: Any,
) -> None:
    demo_page.click('#batches a:text-is("I(Q)")')

    demo_page.wait_for_selector(f'{SHOWN}:text-is("I(Q)")')
    assert demo_page.inner_text('#title') == 'I(Q) demo'
    assert demo_page.inner_text('#network .shown .n') == '3'


def test_a_long_title_of_the_batch_is_cut_in_the_header_and_whole_in_its_tooltip(
    page: Any,
) -> None:
    long = 'A title of a batch that is far too long for the header of the page'
    page.click('[data-tab=batch]')
    page.fill('#batch-title', long)

    page.click('#batch-form [type=submit]')

    page.wait_for_selector(f'{SHOWN}:text-is("{long}")')
    tooltip = page.get_attribute('#network .net-node.shown', 'title')
    assert tooltip.splitlines()[0] == long
    cut = page.locator(SHOWN)
    assert cut.evaluate('e => e.scrollWidth > e.clientWidth')
    assert cut.evaluate('e => getComputedStyle(e).textOverflow') == 'ellipsis'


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
    """The page of the batch ``label`` of ``pages``."""
    with serve(create_app(pages)) as root:
        page = watched(browser)
        page.goto(f'{root}batches/{label}/')
        page.wait_for_selector('#network .net-node.shown')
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


# The network of the header


def test_the_collapsed_header_shows_the_batches_read_the_batch_shown_and_its_readers(
    browser: Any, chain_pages: Pages
) -> None:
    again_of(chain_pages.intake, 'runs', 'other', 'Other')

    with chain_page(browser, chain_pages, 'again') as page:
        titles = seen(page)
        current = page.get_attribute('#network .net-node.shown', 'aria-current')
        tooltip = pill(page, 'Runs').get_attribute('title')
        arrows = page.locator('#network path.chain').count()
        hidden = page.get_attribute('#network svg', 'aria-hidden')
        height = page.locator('header.top').bounding_box()['height']

    assert titles == ['Runs', 'Again', 'Shifted']
    assert current == 'page'
    assert tooltip == 'Runs\nWorkflow: Find\nRows from: runs\nProposal: p1'
    assert (arrows, hidden) == (3, 'true')
    assert height == 102  # Runs and Again, of one workflow, take two rows


def test_a_click_on_another_batch_of_the_collapsed_network_shows_it_and_back_returns(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        go_to(page, 'Shifted')
        shifted = (page.url, seen(page))

        page.go_back()

        page.wait_for_selector(f'{SHOWN}:text-is("Again")')
        assert page.url.endswith('/batches/again/')
    assert shifted[0].endswith('/batches/shifted/')
    assert shifted[1] == ['Runs', 'Again', 'Shifted']


def test_in_the_batches_view_a_click_on_the_network_shows_the_rows_of_a_batch(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        page.click('[data-view=batches]')

        go_to(page, 'Runs')

        assert page.is_visible('#view-rows')


@pytest.fixture
def placed_pages(chain_pages: Pages) -> Pages:
    """
    ``chain_pages`` with Other (``other``) of Runs, Other A and Other B of
    Other, and Deep A and Deep B of Other B.
    """
    intake = chain_pages.intake
    again_of(intake, 'runs', 'other', 'Other')
    again_of(intake, 'other', 'o-a', 'Other A')
    again_of(intake, 'other', 'o-b', 'Other B')
    again_of(intake, 'o-b', 'o-b-a', 'Deep A')
    again_of(intake, 'o-b', 'o-b-b', 'Deep B')
    return chain_pages


@pytest.mark.parametrize(
    ('start', 'path'),
    [
        ('o-b', ['Runs', 'Other', 'Other B', 'Deep A']),
        ('o-b-b', ['Runs', 'Other', 'Other B', 'Deep B']),
    ],
)
def test_going_up_the_chain_and_back_changes_only_which_batch_is_shown(
    browser: Any, placed_pages: Pages, start: str, path: list[str]
) -> None:
    with chain_page(browser, placed_pages, start) as page:
        first = (seen(page), page.inner_text(SHOWN))
        shown = []
        for title in ['Runs', 'Other', first[1]]:
            go_to(page, title)
            shown.append((seen(page), page.inner_text(SHOWN)))

    assert first[0] == path
    assert shown == [(path, 'Runs'), (path, 'Other'), first]


def test_downstream_the_chain_takes_the_batch_shown_latest_else_the_first(
    browser: Any, placed_pages: Pages
) -> None:
    with chain_page(browser, placed_pages, 'runs') as page:
        before = seen(page)
        expand(page)
        pill(page, 'Other').dblclick()
        page.wait_for_selector(f'{SHOWN}:text-is("Other")')
        page.keyboard.press('Escape')
        go_to(page, 'Runs')
        after = seen(page)
        placed_pages.remove('o-a')
        placed_pages.remove('other')
        pill(page, 'Again').wait_for()  # visible: in the chain
        recent = page.evaluate(RECENT)

    assert before == ['Runs', 'Again', 'Shifted']
    assert after == ['Runs', 'Other', 'Other A']
    assert 'other' not in recent


RECENT = """() => Object.values(sessionStorage)
  .map((stored) => JSON.parse(stored).recent)
  .find(Boolean)"""
"""The labels of the batches shown, as the page stores them for the workspace."""


def test_a_click_on_the_batch_shown_expands_the_network_over_the_page_and_selects_it(
    browser: Any, chain_pages: Pages
) -> None:
    again_of(chain_pages.intake, 'runs', 'other', 'Other')

    with chain_page(browser, chain_pages, 'again') as page:
        main = page.locator('main').bounding_box()
        caret = page.inner_text('#network .shown .caret')
        expand(page)
        shown = page.locator('#network .net-node.shown')
        marks = [shown.get_attribute(a) for a in ['aria-expanded', 'aria-pressed']]
        titles = seen(page)
        panel = page.inner_text('#network-panel h2')
        header = page.locator('header.top').bounding_box()
        after = page.locator('main').bounding_box()

    assert (caret, marks) == ('▾', ['true', 'true'])
    assert titles[:3] == ['Runs', 'Again', 'Other']
    assert panel == 'Again'
    assert after == main
    assert header['y'] + header['height'] > main['y'] + 100


def test_expanded_the_batch_shown_is_selected_by_a_click_and_collapses_by_a_second(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Runs').click()
        page.wait_for_selector('#network-panel h2:text-is("Runs")')
        caret = page.inner_text('#network .shown .caret')

        pill(page, 'Again').click()

        page.wait_for_selector('#network-panel h2:text-is("Again")')
        assert page.inner_text('#network .shown .caret') == '▴'
        pill(page, 'Again').click()
        page.wait_for_selector('#network:not(.expanded)')
        assert page.is_hidden('#network-panel')
    assert caret == ''


def test_expanded_a_click_on_another_batch_selects_it_and_the_panel_states_it(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        shown = page.locator('#network-panel button.primary')
        before = (shown.inner_text(), shown.is_disabled())

        pill(page, 'Runs').click()

        page.wait_for_selector('#network-panel h2:text-is("Runs")')
        panel = page.inner_text('#network-panel .panel-info').split('\n')
        pressed = pill(page, 'Runs').get_attribute('aria-pressed')
        after = (shown.inner_text(), shown.is_disabled())
    assert before == ('Shown', True)
    assert after == ('Show rows', False)
    assert pressed == 'true'
    assert panel == ['Runs', 'Find', 'Rows from', 'runs', 'Proposal', 'p1', '2 ready']


def test_show_rows_collapses_the_network_and_shows_the_rows_of_the_batch(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Runs').click()

        page.click('#network-panel button:text-is("Show rows")')

        shows(page, 'Runs')
        assert page.is_visible('#network:not(.expanded)')
        assert page.is_visible('#view-rows')


def test_a_double_click_on_a_batch_of_the_expanded_network_collapses_it_and_shows_it(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)

        pill(page, 'Shifted').dblclick()

        shows(page, 'Shifted')
        assert page.is_visible('#network:not(.expanded)')


def test_back_while_the_network_is_expanded_selects_the_batch_it_shows(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Shifted').dblclick()
        shows(page, 'Shifted')
        expand(page)
        pill(page, 'Runs').click()
        page.wait_for_selector('#network-panel h2:text-is("Runs")')

        page.go_back()

        shows(page, 'Again')
        assert page.is_visible('#network.expanded')
        assert page.inner_text('#network-panel h2') == 'Again'


def test_a_double_click_on_the_batch_shown_leaves_the_network_expanded_and_the_history(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)  # selects the batch shown, so that its next click collapses
        entries = page.evaluate('history.length')

        pill(page, 'Again').dblclick()

        page.wait_for_timeout(300)  # the end of the transition of the header
        assert page.is_visible('#network.expanded')
        assert page.evaluate('history.length') == entries


def test_in_the_batches_view_a_click_on_the_batch_shown_shows_its_rows(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        page.click('[data-view=batches]')

        pill(page, 'Again').click()

        page.wait_for_selector('#view-rows')
        assert page.is_visible('#network:not(.expanded)')


def test_in_the_batches_view_the_batch_shown_has_no_caret_of_a_drop_down(
    browser: Any, chain_pages: Pages
) -> None:
    caret = '#network .net-node.shown .caret'
    with chain_page(browser, chain_pages, 'again') as page:
        rows = page.inner_text(caret)

        page.click('[data-view=batches]')

        assert (rows, page.inner_text(caret)) == ('▾', '')


def test_a_press_outside_the_header_collapses_the_network(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)

        page.mouse.click(700, page.viewport_size['height'] - 10)

        page.wait_for_selector('#network:not(.expanded)')


def test_the_button_of_the_panel_follows_a_change_of_view_at_once(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        # No count answers, so that only the change of view draws the panel.
        page.route('**/api/batches/counts', lambda route: None)

        page.click('[data-view=batches]')

        shown = page.locator('#network-panel button.primary')
        assert (shown.inner_text(), shown.is_disabled()) == ('Show rows', False)
        page.unroute('**/api/batches/counts')


def test_a_focused_pill_keeps_the_focus_when_the_network_is_drawn_again(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        pill(page, 'Shifted').focus()

        again_of(chain_pages.intake, 'runs', 'other', 'Other')

        pill(page, 'Other').wait_for(state='attached')
        assert page.evaluate('document.activeElement.dataset.key') == 'shifted'


def test_a_focused_button_of_the_panel_keeps_the_focus_when_the_facts_change(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Runs').click()
        page.focus('#network-panel button:text-is("Show rows")')

        chain_pages.intake.manager.change('runs', description='Changed')

        page.wait_for_selector('#network-panel .description:text-is("Changed")')
        assert page.evaluate('document.activeElement.textContent') == 'Show rows'


def test_a_focused_link_of_the_panel_keeps_the_focus_when_the_facts_change(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        page.focus('#network-panel .panel-info a:text-is("Runs")')

        chain_pages.intake.manager.change('again', description='Changed')

        page.wait_for_selector('#network-panel .description:text-is("Changed")')
        assert page.evaluate('document.activeElement.textContent') == 'Runs'


def test_the_panel_states_what_the_latest_state_and_count_state(
    browser: Any, chain_pages: Pages
) -> None:
    need = {'params': ['Masks'], 'givers': [], 'batches': []}
    answer = {
        'rows': {'shifted': {'done': 5}},
        'failed': {},
        'summaries': {'shifted': 'runs 1 to 5'},
        'placeholders': [],
        'unmet': {PLAIN.name: [need]},
    }
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Shifted').click()
        page.wait_for_selector('#network-panel h2:text-is("Shifted")')

        page.route('**/api/batches/counts', lambda r: r.fulfill(json=answer))
        chain_pages.intake.manager.change('runs', title='Morning')
        chain_pages.intake.manager.change('shifted', title='Moved', description='Later')

        page.wait_for_selector('#network-panel .pill:text-is("5 done")')
        page.wait_for_selector('#network-panel .description:text-is("Later")')
        facts = page.inner_text('#network-panel .panel-info').split('\n')
    assert facts == [
        'Moved',
        'Plain',
        'Rows from',
        'shifted of Morning and Again',
        'Summary',
        'runs 1 to 5',
        '5 done',
        'Masks: no workflow here gives it.',
        '',
        'Later',
    ]


def test_escape_collapses_the_network_and_the_focus_goes_to_the_batch_shown(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        pill(page, 'Runs').click()
        page.focus('#network-panel button:text-is("Show rows")')

        page.keyboard.press('Escape')

        page.wait_for_selector('#network:not(.expanded)')
        assert page.evaluate('document.activeElement.matches(".net-node.shown")')


def test_enter_and_space_on_a_pill_act_as_a_click(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        page.focus('#network .net-node.shown')
        page.keyboard.press('Enter')
        page.wait_for_selector('#network.expanded')
        pill(page, 'Shifted').focus()

        page.keyboard.press('Space')

        page.wait_for_selector('#network-panel h2:text-is("Shifted")')


READING = """nodes => nodes
  .toSorted((a, b) => a.offsetTop - b.offsetTop || a.offsetLeft - b.offsetLeft)
  .map((node) => [node.dataset.key, node.offsetTop])"""


def test_tab_passes_the_pills_of_the_expanded_network_row_by_row_from_the_left(
    browser: Any, placed_pages: Pages
) -> None:
    with chain_page(browser, placed_pages, 'again') as page:
        expand(page)
        reading = page.eval_on_selector_all('#network .net-node', READING)
        keys = [key for key, _ in reading]
        page.focus(f'#network .net-node[data-key="{keys[0]}"]')
        tabbed = [page.evaluate('document.activeElement.dataset.key')]
        for _ in keys[1:]:
            page.keyboard.press('Tab')
            tabbed.append(page.evaluate('document.activeElement.dataset.key'))

    assert len({top for _, top in reading}) > 2
    assert tabbed == keys


def test_a_collapsed_header_of_one_row_is_as_tall_as_its_lead(page: Any) -> None:
    header = page.locator('header.top').bounding_box()['height']
    lead = page.locator('.lead').bounding_box()['height']

    assert header == lead


def test_the_network_stays_expanded_at_a_reload(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)

        page.reload()

        page.wait_for_selector('#network.expanded .net-node.shown')
        assert page.is_visible('#network-panel')


def test_in_a_narrow_window_the_network_scrolls_and_the_files_menu_stays(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'shifted') as page:
        page.set_viewport_size({'width': 600, 'height': 700})
        network = page.locator('#network').bounding_box()
        files = page.locator('#files').bounding_box()
        scrolls = page.eval_on_selector(
            '#network', 'e => e.scrollWidth > e.clientWidth'
        )

    assert scrolls
    assert network['x'] + network['width'] <= files['x']
    assert files['x'] + files['width'] <= 600


IN_VIEW = """network => {
  const box = network.getBoundingClientRect();
  const shown = network.querySelector('.net-node.shown').getBoundingClientRect();
  return box.left <= shown.left && shown.right <= box.right;
}"""
"""Whether the network shows the whole width of the pill of the batch shown."""


def test_a_narrower_window_scrolls_the_batch_shown_into_view(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'shifted') as page:
        page.set_viewport_size({'width': 700, 'height': 700})

        page.wait_for_function(IN_VIEW, arg=page.query_selector('#network'))


def test_in_a_narrow_window_a_change_of_batch_scrolls_the_batch_shown_into_view(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'runs') as page:
        page.set_viewport_size({'width': 700, 'height': 700})

        to_batch(page, 'Shifted')

        assert page.eval_on_selector('#network', IN_VIEW)


def test_collapsing_after_a_sideways_scroll_brings_the_batch_shown_into_view(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'shifted') as page:
        page.set_viewport_size({'width': 700, 'height': 700})
        expand(page)
        page.eval_on_selector('#network', 'e => (e.scrollLeft = 0)')

        page.keyboard.press('Escape')

        page.wait_for_selector('#network:not(.expanded)')
        assert page.eval_on_selector('#network', IN_VIEW)


def test_the_expanded_header_fits_a_short_window_and_its_network_scrolls(
    browser: Any, placed_pages: Pages
) -> None:
    with chain_page(browser, placed_pages, 'again') as page:
        page.set_viewport_size({'width': 1280, 'height': 400})

        expand(page)

        header = page.locator('header.top').bounding_box()
        button = page.locator('#network-panel button.primary').bounding_box()
        assert header['y'] + header['height'] < 400
        assert button['y'] + button['height'] < header['y'] + header['height']
        assert page.eval_on_selector('#network', 'e => e.scrollHeight > e.clientHeight')


def test_the_other_batches_of_a_column_are_grouped_by_workflow(
    browser: Any, chain_pages: Pages
) -> None:
    # Labels before ``runs``: the list holds them first, in this order.
    manager = chain_pages.intake.manager
    manager.create(PLAIN.name, title='Plain 1', label='p-1')
    manager.create(STAGED.name, title='Staged 1', label='q-1')
    manager.create(PLAIN.name, title='Plain 2', label='r-1')

    with chain_page(browser, chain_pages, 'runs') as page:
        expand(page)
        titles = [t for t in seen(page) if t[-1].isdigit()]

    assert titles == ['Plain 1', 'Plain 2', 'Staged 1']


def test_without_export_specs_no_column_is_titled_exports(
    browser: Any, chain_pages: Pages
) -> None:
    chain_pages.intake.manager.create(toys.SERIES.name, title='Series')

    with chain_page(browser, chain_pages, 'again') as page:
        expand(page)
        titles = page.locator('#network .net-column').all_inner_texts()

    assert titles[-1] == 'SERIES'


def test_a_column_without_a_pill_takes_no_room_in_the_network(
    browser: Any, chain_pages: Pages
) -> None:
    with chain_page(browser, chain_pages, 'again') as page:
        # The state puts an empty column between any two.
        page.route('**/api/state*', spread)
        page.reload()
        page.wait_for_selector('#network .net-node.shown')
        lefts = page.eval_on_selector_all(
            '#network .net-node', 'ns => ns.map((n) => n.offsetLeft)'
        )

    assert sorted(set(lefts)) == [0, 214]


def spread(route: Any) -> None:
    """Answer the state with an empty column before each column but the first."""
    response = route.fetch()
    state = response.json()
    columns = state['network']['columns']
    state['network']['columns'] = {spec: 2 * c for spec, c in columns.items()}
    route.fulfill(response=response, json=state)


def test_the_batches_of_the_chain_in_one_column_stack_in_list_order(
    browser: Any, chain_pages: Pages
) -> None:
    # Zeta reads no batch, as Runs; Again reads Runs. The list holds Zeta
    # last, by its label.
    intake = chain_pages.intake
    intake.create(FIND.name, title='Zeta', source='runs', label='zeta')
    intake.create(
        PLAIN.name,
        title='Shifted 2',
        source='shifted',
        upstream={'runs': 'zeta', 'find': 'again'},
        label='shifted-2',
    )

    with chain_page(browser, chain_pages, 'shifted-2') as page:
        assert seen(page) == ['Runs', 'Again', 'Zeta', 'Shifted 2']


def test_the_list_indents_each_batch_under_the_batch_that_it_is_placed_under(
    browser: Any, chain_pages: Pages
) -> None:
    again_of(chain_pages.intake, 'runs', 'other', 'Other')

    with chain_page(browser, chain_pages, 'shifted') as page:
        page.click('[data-view=batches]')
        page.wait_for_selector('#batches tr.item')
        listed = page.eval_on_selector_all('#batches tr.item', LISTED)

    assert listed == [
        ['Runs', '8px'],
        ['Again', '28px'],
        ['Shifted', '48px'],
        ['Other', '28px'],
    ]


LISTED = """rows => rows.map((row) => [
  row.querySelector('a').textContent,
  getComputedStyle(row.cells[0]).paddingLeft,
])"""
"""The title of each row of a list, and the indent of its first cell."""


# A change of batch: what stays and what goes


def test_a_plot_drawn_while_the_batches_are_shown_fits_its_box_in_the_rows_view(
    page: Any, url: str, client: Client
) -> None:
    page.click('[data-view=batches]')
    assert page.request.post(f'{url}api/reduce', data={'which': 'all'}).ok
    client.wait(client.records())
    page.wait_for_selector('#plot .main-svg', state='attached')

    rows_view(page)

    page.wait_for_function(
        "(() => { const p = document.querySelector('#plot .figure-plot');"
        " const drawn = p?.querySelector('.main-svg');"
        " return drawn && p.clientWidth > 200"
        " && drawn.clientWidth === p.clientWidth; })()"
    )


def test_a_click_on_a_title_with_a_modifier_key_opens_the_batch_in_a_new_tab(
    second: str, page: Any
) -> None:
    page.click('[data-view=batches]')

    with page.context.expect_page() as opened:
        page.click('#batches a:text-is("Other")', modifiers=['Control'])

    opened.value.wait_for_selector(f'{SHOWN}:has-text("Other")')
    assert opened.value.url.endswith(f'/batches/{second}/')
    assert page.url.endswith('/batches/scan/')
    assert 'Scan' in page.inner_text(SHOWN)
    opened.value.close()


def test_back_and_forward_change_the_batch_in_place(second: str, page: Any) -> None:
    page.evaluate(KEEP)
    to_batch(page, 'Other')

    page.go_back()
    shows(page, 'Scan')
    assert page.is_visible('#view-batches')
    page.go_forward()
    shows(page, 'Other')

    assert page.locator('#rows .tabulator-row').count() == 1
    assert page.is_visible('#view-rows')
    page.go_back()
    shows(page, 'Scan')
    rows_view(page)
    assert page.locator('#rows .tabulator-row').count() == 3
    assert page.evaluate(KEPT)


def test_each_batch_keeps_its_filter_selection_and_sort_and_the_page_its_tab(
    second: str, page: Any
) -> None:
    page.click('#rows .tabulator-col[tabulator-field=name]')
    select(page, 'water')
    page.click('.chip.st-ready')
    page.click('[data-tab=row]')

    to_batch(page, 'Other')
    page.wait_for_selector('.chip.st-all[aria-pressed=true]')
    assert page.inner_text('#selection') == ''
    assert page.get_attribute('[data-tab=row]', 'aria-selected') == 'true'
    page.go_back()

    shows(page, 'Scan')
    rows_view(page)
    page.wait_for_selector('#tab-row h2:text-is("water")')
    assert page.inner_text('#selection') == '1 selected'
    assert page.get_attribute('.chip.st-ready', 'aria-pressed') == 'true'
    assert page.evaluate(PILLS) == ['ready'] * 3
    names = page.locator('#rows .tabulator-row [tabulator-field=name]')
    assert names.all_inner_texts() == ['oil', 'sds', 'water']


def test_a_tab_stored_under_a_name_that_no_tab_has_shows_the_result(
    page: Any,
) -> None:
    page.click('[data-tab=settings]')
    page.evaluate("""() => {
      const key = Object.keys(sessionStorage).find(
        (k) => sessionStorage.getItem(k).includes('"tab"'));
      sessionStorage.setItem(key, JSON.stringify({page: 'rows', tab: 'output'}));
    }""")

    page.reload()

    page.wait_for_selector('#rows .tabulator-row')
    assert page.get_attribute('[data-tab=result]', 'aria-selected') == 'true'
    assert page.is_visible('#tab-result')


def test_nothing_of_the_batch_before_stays_after_a_change(
    second: str, page: Any, url: str, client: Client, manager: BatchManager
) -> None:
    sent: list[str] = []
    page.on('request', lambda r: sent.append(r.url) if r.method == 'POST' else None)
    to_batch(page, 'Other')
    reduce_rows(page, url.replace('/scan/', f'/{second}/'), client, '2')
    page.wait_for_selector('#plot .main-svg')
    select(page, 'sds')
    page.click('.chip.st-done')
    cell(page, 'sds', 'thickness').click()
    editor(page).fill('thick')
    editor(page).press('Enter')
    page.wait_for_selector('#message:has-text("thick is not a number")')
    page.click('[data-tab=settings]')
    page.click(BINS)
    page.keyboard.press('Control+a')
    page.keyboard.type('9')
    sent.clear()
    hold(page, 'api/plot')

    page.go_back()

    shows(page, 'Scan')
    held(page, 1)
    assert page.locator('#legend li').count() == 0
    release(page, 0)
    rows_view(page)
    page.wait_for_selector('#plot[hidden]', state='attached')  # in the tab Result
    assert page.evaluate(PILLS) == ['ready'] * 3
    assert page.inner_text('#selection') == ''
    assert page.is_hidden('#message')
    assert page.input_value(BINS) != '9'
    assert page.is_hidden('#draft.changed')
    page.click('[data-tab=row]')
    assert 'Select a row' in page.inner_text('#tab-row')
    # The value typed goes to the draft of the batch it was typed for.
    other = url.replace('/scan/', f'/{second}/')
    assert [u for u in sent if '/api/settings' in u] == [f'{other}api/settings']
    assert manager.batch(second).settings == {}


def test_a_change_closes_the_menus_dialogs_and_forms_of_the_batch_before(
    second: str, page: Any
) -> None:
    to_batch(page, 'Other')
    page.click('[data-tab=batch]')
    page.fill('#batch-title', ' ')
    page.click('#batch-form [type=submit]')
    page.wait_for_selector('#batch-problem:has-text("a title that is not empty")')
    page.errors.clear()
    page.fill('#batch-title', 'Typed')
    add_rows(page, '#add-row')
    page.keyboard.type('typed')
    page.click('#files .menu-button')
    page.go_back()
    shows(page, 'Scan')
    assert page.input_value('#batch-title') == 'Scan'
    assert page.inner_text('#batch-problem') == ''
    assert page.is_hidden('#add-form')
    assert page.is_hidden('#files .menu-items')
    page.go_forward()
    shows(page, 'Other')
    add_rows(page, '#add-rows-open')
    page.wait_for_selector('#add-rows[open]')

    page.go_back()

    shows(page, 'Scan')
    assert page.is_hidden('#add-rows')
    assert page.input_value('#batch-title') == 'Scan'


def test_an_answer_for_the_batch_before_is_dropped(
    second: str, page: Any, batch: Batch, manager: BatchManager
) -> None:
    hold(page, 'api/cells')
    cell(page, 'water', 'thickness').click()
    editor(page).fill('2.5')
    editor(page).press('Enter')
    held(page, 1)

    to_batch(page, 'Other')
    release(page, 0)
    page.wait_for_timeout(300)

    assert page.locator('#rows .tabulator-row').count() == 1
    assert 'Other' in page.inner_text(SHOWN)
    assert batch.table().at['1', 'thickness'] == 2.5
    assert list(manager.batch(second).table()['thickness']) == [5.0]


def test_a_value_typed_goes_to_its_batch_after_an_action_on_its_way(
    second: str, page: Any
) -> None:
    hold(page, 'api/relist')
    page.click('#relist')
    held(page, 1)
    page.click('[data-tab=settings]')
    page.click(BINS)
    page.keyboard.press('Control+a')
    page.keyboard.type('9')

    to_batch(page, 'Other')
    release(page, 0)
    page.wait_for_timeout(300)
    assert 'Other' in page.inner_text(SHOWN)
    page.go_back()

    shows(page, 'Scan')
    rows_view(page)
    page.wait_for_selector('#draft.changed')
    assert page.input_value(BINS) == '9'


def test_a_file_asked_for_before_a_change_is_saved(second: str, page: Any) -> None:
    hold(page, 'api/table.csv')
    page.click('#files .menu-button')
    page.click('[data-file="table.csv"]')
    held(page, 1)
    to_batch(page, 'Other')

    with page.expect_download() as saved:
        release(page, 0)

    assert saved.value.suggested_filename == 'table.csv'
    assert 'water' in Path(saved.value.path()).read_text()


def test_the_focus_on_a_title_in_the_list_stays_while_it_counts(
    second: str, page: Any
) -> None:
    page.click('[data-view=batches]')
    page.wait_for_selector('#batches .pill')
    page.focus('#batches a:text-is("Other")')

    with page.expect_response('**/api/batches/counts'):
        pass
    page.wait_for_timeout(100)
    assert page.evaluate('document.activeElement.textContent') == 'Other'
    page.keyboard.press('Enter')

    shows(page, 'Other')


def test_the_focus_on_a_title_in_the_list_stays_when_a_batch_is_made_elsewhere(
    second: str, page: Any, intake: Intake
) -> None:
    page.click('[data-view=batches]')
    page.focus('#batches a:text-is("Other")')

    toys.from_pairs(intake, STAGED.name, title='Third', label='third')

    page.wait_for_selector('#batches a:text-is("Third")')
    assert page.evaluate('document.activeElement.textContent') == 'Other'


def test_the_list_states_the_title_and_the_counts_that_a_poll_brings(
    page: Any, batch: Batch, sample: Measure, client: Client, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    listed = page.locator('#batches tr[aria-current=page]')
    listed.locator('.pill:text-is("3 ready")').wait_for()

    manager.change('scan', title='Morning', description='Changed')
    sample(4, 'r4')
    batch.set_table(toys.rows(client))

    listed.locator('.pill:text-is("4 ready")').wait_for()
    assert listed.locator('td.n').inner_text() == '4 rows'
    assert listed.locator('a').inner_text() == 'Morning'
    assert listed.locator('.description').inner_text() == 'Changed'


def test_selecting_the_text_of_a_batch_in_the_list_does_not_show_it(
    second: str, page: Any
) -> None:
    page.click('[data-view=batches]')

    page.dblclick(f'#batches small:text-is("{second}")')
    assert page.evaluate('getSelection().toString()') == second
    description = page.locator('#batches .hint:text-is("The second series")')
    description.click(position={'x': 2, 'y': 5})
    page.mouse.down()
    page.mouse.move(400, description.bounding_box()['y'] + 5)
    page.mouse.up()
    page.wait_for_timeout(300)

    assert page.url.endswith('/batches/scan/')
    assert page.evaluate('getSelection().toString()') != ''


def test_a_change_while_the_server_does_not_answer_says_so_and_shows_no_batch(
    second: str, page: Any
) -> None:
    page.route(f'**/{second}/api/state*', lambda route: route.abort())
    page.click('[data-view=batches]')
    page.click('#batches a:text-is("Other")')

    page.wait_for_selector('#offline:has-text("The server does not answer.")')
    page.wait_for_selector('body.no-batch:not([inert])')
    assert page.is_hidden('#view-rows')
    assert page.is_hidden('#network')
    page.unroute(f'**/{second}/api/state*')
    shows(page, 'Other')
    page.wait_for_selector('#offline', state='hidden')
    assert page.is_visible('.right')
    assert all('ERR_FAILED' in e for e in page.errors)
    page.errors.clear()
    # The view chosen by the click on the title, also after a reload.
    assert page.is_visible('#view-rows')
    page.reload()
    page.wait_for_selector('#rows .tabulator-row')
    assert page.is_visible('#view-rows')


def test_a_refused_header_of_the_batch_before_is_the_message_of_the_page(
    second: str, page: Any
) -> None:
    hold(page, 'api/batch')  # also the list and its counts, which do not matter
    page.click('[data-tab=batch]')
    page.fill('#batch-title', ' ')
    page.click('#batch-form [type=submit]')
    held(page, 1)

    page.click('[data-view=batches]')
    page.click('#batches a:text-is("Other")')
    shows(page, 'Other')
    release(page, 0)

    page.wait_for_selector('#message:has-text("a title that is not empty")')
    assert page.inner_text('#message .message-text strong').startswith('Scan: ')
    assert page.inner_text('#batch-problem') == ''
    assert page.input_value('#batch-title') == 'Other'
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


def test_a_refused_table_of_the_batch_before_is_the_message_of_the_page(
    second: str, page: Any, tmp_path: Path
) -> None:
    bad = tmp_path / 'bad.csv'
    bad.write_text('name,thickness\nwater,1\n')
    hold(page, 'api/table?')
    page.set_input_files('#pick-table', bad)
    held(page, 1)

    to_batch(page, 'Other')
    release(page, 0)

    page.wait_for_selector('#message:has-text("bad.csv")')
    assert page.inner_text('#message .message-text strong').startswith('Scan: ')
    assert page.locator('#rows .tabulator-row').count() == 1
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


@pytest.mark.parametrize('start', ['', 'batches/gone/'])
def test_one_poll_runs_after_changes_from_the_root_or_a_batch_not_shown(
    browser: Any, second: str, url: str, start: str
) -> None:
    page = watched(browser)
    page.goto(url.removesuffix('batches/scan/') + start)
    page.wait_for_selector('#batches tbody tr:has-text("Other")')
    page.errors.clear()  # the batch gone answers 404
    page.evaluate(KEEP)

    for title in ['Scan', 'Other', 'Scan', 'Other']:
        to_batch(page, title)
        shows(page, title)
    page.go_back()
    shows(page, 'Scan')

    assert asked(page, '/api/state', seconds=3) <= 4
    assert page.evaluate(KEPT)
    page.close()
    assert page.errors == []


def test_a_change_while_rows_run_ends_with_the_counts_of_both_batches_right(
    second: str, page: Any, client: Client, gate: Gate
) -> None:
    gate.close()
    page.click('#reduce')
    page.wait_for_selector('#reduce.running')
    page.click('[data-view=batches]')
    page.wait_for_selector('#batches tr:has-text("Scan") .pill:text-is("3 running")')

    page.click('#batches a:text-is("Other")')
    shows(page, 'Other')
    gate.open()
    client.wait(client.records())
    page.click('[data-view=batches]')

    page.wait_for_selector('#batches tr:has-text("Scan") .pill:text-is("3 done")')
    assert page.inner_text('#batches tr:has-text("Other") td:nth-child(3)') == '1 ready'
    page.go_back()
    shows(page, 'Scan')
    rows_view(page)
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    assert page.is_hidden('.chip.st-running')


# Making a batch


def fill_new_batch(page: Any, title: str) -> None:
    """Fill the form "New batch", open, for a batch with the column Thickness."""
    page.fill('#new-title', title)
    page.check('#new-columns input[value=thickness]')


def test_a_person_makes_a_batch_and_lands_on_its_page(
    page: Any, manager: BatchManager, intake: Intake
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    assert page.is_checked('#new-columns input[value=sample]')
    assert page.is_disabled('#new-columns input[value=sample]')

    fill_new_batch(page, 'Afternoon')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Afternoon")')
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Afternoon')
    assert page.url.endswith(f'/batches/{label}/')
    page.wait_for_selector('.chip.st-all .n:text-is("3")')
    assert manager.batch(label).parameter_columns == (
        'sample',
        'transmission',
        'thickness',
    )
    assert intake.following == ()  # Follow is off unless ticked
    assert page.is_hidden('#stop-follow')


def test_the_form_new_batch_starts_with_the_source_and_columns_of_the_batch_shown(
    page: Any,
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.wait_for_selector('#new-columns input[value=thickness]')

    assert page.inner_text('#new-source option:checked') == 'from pairs'
    assert page.is_checked('#new-columns input[value=thickness]')


def test_a_batch_made_after_apply_starts_with_the_settings_applied(
    page: Any, batch: Batch, manager: BatchManager
) -> None:
    kept = stop(page, 'settings/apply')
    page.click('[data-tab=settings]')
    page.fill(BINS, '5')
    page.click('#settings-apply')
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    fill_new_batch(page, 'Afternoon')

    page.click('#new-batch [type=submit]')
    send(page, kept)

    page.wait_for_selector(f'{SHOWN}:has-text("Afternoon")')
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Afternoon')
    assert batch.settings['binning'] == {'bins': 5}
    assert manager.batch(label).settings['binning'] == {'bins': 5}


def test_a_batch_made_with_follow_follows_next_to_the_one_named_at_the_box(
    page: Any, manager: BatchManager, intake: Intake
) -> None:
    toys.from_pairs(intake, STAGED.name, title='Other', follow=True)
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.wait_for_selector('#new-follow-other:text-is("Other follows.")')
    assert not page.is_checked('#new-follow input')

    page.check('#new-follow input')
    page.wait_for_selector(
        '#new-follow-other:text-is('
        '"3 rows taken are reduced at once. Other follows too.")'
    )
    page.select_option('#new-source', label='none: no rows')
    assert page.is_hidden('#new-follow')
    page.select_option('#new-source', label='from pairs')
    fill_new_batch(page, 'Evening')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Evening")')
    page.wait_for_selector('#stop-follow:not([hidden])')
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Evening')
    assert len(intake.following) == 2
    assert label in intake.following


def test_follow_opens_the_end_of_the_range(page: Any, manager: BatchManager) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    last = '#new-batch select[name=last]'
    page.wait_for_selector(f'{last} option[value="2"]', state='attached')
    page.select_option(last, '2')
    page.wait_for_selector('#new-rows:text-is("The batch gets 2 rows.")')

    page.check('#new-follow input')

    page.wait_for_selector('#new-rows:text-is("The batch gets 3 rows.")')
    assert page.is_disabled(last)
    assert page.inner_text(f'{last} option:checked') == (
        'open: Follow adds every later row'
    )
    page.uncheck('#new-follow input')
    assert page.is_enabled(last)


def test_a_batch_of_the_rows_that_arrive_later_is_made_without_rows_and_follows(
    page: Any, manager: BatchManager, intake: Intake
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    first = '#new-batch select[name=first]'
    later = 'no row now'
    page.wait_for_selector(f'{first} option:text-is("{later}")', state='attached')

    page.select_option(first, label=later)
    page.wait_for_selector('#new-rows:text-is("The batch gets 0 rows.")')
    page.check('#new-follow input')
    assert page.inner_text('#new-follow-other') == (
        'The batch gets only the rows that arrive later.'
    )
    fill_new_batch(page, 'Later')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Later")')
    page.wait_for_selector('#stop-follow:not([hidden])')
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Later')
    assert intake.following == (label,)
    assert manager.batch(label).table().empty
    said = 'No rows yet. Follow adds the rows of the runs that arrive.'
    page.wait_for_selector(f'#rows .empty:text-is("{said}")')


def test_a_description_of_two_lines_shows_in_two_lines(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    fill_new_batch(page, 'Afternoon')
    page.fill('#new-description', '1 mm cells\n2 mm cells')
    page.click('#new-batch [type=submit]')
    page.wait_for_selector(f'{SHOWN}:has-text("Afternoon")')

    page.click('[data-tab=batch]')
    assert page.input_value('#batch-description') == '1 mm cells\n2 mm cells'
    page.click('[data-view=batches]')

    (header,) = (h for h in manager.headers().values() if h.title == 'Afternoon')
    assert header.description == '1 mm cells\n2 mm cells'
    listed = page.locator('#batches .description', has_text='1 mm cells')
    assert listed.inner_text() == '1 mm cells\n2 mm cells'


def test_a_refusal_of_the_range_shows_at_the_form_and_makes_nothing(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    last = '#new-batch select[name=last]'
    page.wait_for_selector(f'{last} option[value="1"]', state='attached')
    page.select_option('#new-batch select[name=first]', '3')
    page.select_option(last, '1')
    refused = 'the row 3 comes after the row 1'
    page.wait_for_selector(f'#new-rows:has-text("{refused}")')

    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'#new-problem:has-text("{refused}")')
    assert page.is_hidden('#message')
    assert page.is_enabled('#new-batch [type=submit]')
    assert [h.title for h in manager.headers().values()] == ['Scan']
    assert len(page.errors) == 2  # the listing of the range, and Make
    assert all('status of 422' in e for e in page.errors)
    page.errors.clear()


def test_a_batch_made_without_a_title_has_the_title_of_its_workflow(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    workflow = page.inner_text('#new-spec option:checked')
    assert page.get_attribute('#new-title', 'placeholder') == workflow

    page.fill('#new-title', ' ')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("{workflow}")')
    assert sorted(h.title for h in manager.headers().values()) == sorted(
        ['Scan', workflow]
    )


def test_the_form_new_batch_asks_for_the_workflow_first_and_the_title_last(
    page: Any,
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.wait_for_selector('#new-batch:not([hidden])')

    asked = page.locator(
        '#new-batch :is(select, input, textarea):visible'
    ).evaluate_all('fields => fields.map(f => f.id || f.name)')

    assert page.evaluate('document.activeElement.id') == 'new-spec'
    assert asked[:2] == ['new-spec', 'new-source']
    assert asked[-2:] == ['new-title', 'new-description']


def test_a_double_click_on_make_makes_one_batch(
    page: Any, url: str, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    sent: list[str] = []
    page.on('request', lambda r: sent.append(r.url) if r.method == 'POST' else None)

    fill_new_batch(page, 'Once')
    page.dblclick('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Once")')
    assert [u for u in sent if u.endswith('/api/batches')] == [f'{url}api/batches']
    assert sorted(h.title for h in manager.headers().values()) == ['Once', 'Scan']


def test_a_batch_is_made_of_the_range_of_rows_chosen_of_the_source(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.wait_for_selector(
        '#new-batch select[name=first] option[value="2"]', state='attached'
    )

    page.select_option('#new-batch select[name=first]', '2')
    page.wait_for_selector('#new-rows:text-is("The batch gets 2 rows.")')
    page.fill('#new-title', 'Later')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Later")')
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Later')
    assert list(manager.batch(label).table().index) == ['2', '3']


def test_rows_picked_in_the_dialog_are_added_from_the_runs(
    page: Any, batch: Batch, sample: Measure
) -> None:
    sample(4, 'ethanol')
    sample(5, 'acetone', partner=False)

    add_rows(page, '#add-rows-open')
    page.wait_for_selector(
        '#add-rows-list tr:has-text("acetone") .pill:text-is("incomplete")'
    )
    page.check('#add-rows-list input[aria-label=ethanol]')
    page.click('#add-rows [value=add]')

    page.wait_for_selector('#rows .tabulator-row:has-text("ethanol")')
    assert list(batch.table().index) == ['1', '2', '3', '4']


@pytest.fixture
def chained(
    browser: Any,
    manager: BatchManager,
    sample: Measure,
    fake: FakeFiles,
) -> Iterator[Any]:
    """
    The page of the batch Find (``find``) of runs 1 and 2, done, of an intake
    of ``CHAINED``. Run 2 takes its offset by run 1.
    """
    sample(1, 'water')
    fake.correct(sample(2, 'sds'), by='1')
    intake = Intake(manager, sources=CHAINED)
    intake.create(FIND.name, title='Find', source='samples', label='find')
    reduce_again(manager, 'find', '1', '2')
    pages = Pages(intake, interval=0.2)
    with serve(create_app(pages)) as root:
        page = watched(browser)
        page.goto(f'{root}batches/find/')
        page.wait_for_selector('#rows .tabulator-row')
        yield page
        page.close()
    assert page.errors == []


def reduce_again(manager: BatchManager, label: str, *keys: str) -> None:
    """Reduce the rows ``keys`` of the batch ``label`` and wait for them."""
    batch = manager.batch(label)
    batch.client.wait(list(batch.reduce(list(keys)).values()))


def make_chain(page: Any) -> None:
    """Make the batch Chain of Plain on the form, from ``offset-by``, reading Find."""
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.select_option('#new-spec', label='Plain')
    page.select_option('#new-source', label='from offset-by')
    page.wait_for_selector('#new-rows:has-text("The batch gets 1 row;")')
    assert page.inner_text('#new-upstream-find option:checked') == 'Find'
    page.fill('#new-title', 'Chain')
    page.click('#new-batch [type=submit]')
    page.wait_for_selector(f'{SHOWN}:has-text("Chain")')
    page.wait_for_selector('#rows .tabulator-row:has-text("sds")')


def sources_offered(page: Any) -> list[str]:
    """The choices of Rows of the form "New batch"."""
    return page.locator('#new-source option').all_inner_texts()


def test_the_form_new_batch_lists_the_row_sources_that_fit_the_workflow_chosen(
    chained: Any,
) -> None:
    chained.click('[data-view=batches]')
    chained.click('#new-batch-open')
    chained.wait_for_selector('#new-batch:not([hidden])')
    always = ['from a table file', 'none: no rows']
    assert chained.inner_text('#new-spec option:checked') == 'Find'
    assert sources_offered(chained) == ['from samples', *always]

    chained.select_option('#new-spec', label='Plain')

    assert sources_offered(chained) == [
        'from pairs',
        'from samples',
        'from offset-by',
        *always,
    ]
    # the source of the batch shown, since it fits
    assert chained.inner_text('#new-source option:checked') == 'from samples'


def test_a_workflow_that_no_row_source_fits_starts_without_rows(chained: Any) -> None:
    chained.click('[data-view=batches]')
    chained.click('#new-batch-open')
    chained.wait_for_selector('#new-batch:not([hidden])')

    chained.select_option('#new-spec', label='Series')

    assert sources_offered(chained) == ['from a table file', 'none: no rows']
    assert chained.inner_text('#new-source option:checked') == 'none: no rows'
    assert chained.inner_text('#new-rows') == (
        'No row source fits Series. '
        'The batch starts without rows: add them, or load a table.'
    )
    assert chained.is_hidden('#new-range')


def test_a_change_of_workflow_keeps_the_way_a_person_chose_to_get_rows(
    chained: Any,
) -> None:
    chained.click('[data-view=batches]')
    chained.click('#new-batch-open')
    chained.wait_for_selector('#new-batch:not([hidden])')
    chained.select_option('#new-source', label='from a table file')

    chained.select_option('#new-spec', label='Plain')

    assert chained.inner_text('#new-source option:checked') == 'from a table file'
    assert chained.is_visible('#new-file')


def test_a_change_of_workflow_keeps_the_range_of_a_source_that_fits_both(
    page: Any,
) -> None:
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    last = '#new-batch select[name=last]'
    page.wait_for_selector(f'{last} option[value="2"]', state='attached')
    page.select_option(last, '2')
    page.wait_for_selector('#new-rows:text-is("The batch gets 2 rows.")')

    page.select_option('#new-spec', label='Plain')

    assert page.inner_text('#new-source option:checked') == 'from pairs'
    assert page.input_value(last) == '2'
    assert page.inner_text('#new-rows') == 'The batch gets 2 rows.'


def test_a_batch_that_reads_another_is_made_on_the_form_and_names_the_rows_read(
    chained: Any, manager: BatchManager
) -> None:
    make_chain(chained)

    assert cell(chained, 'sds', 'offset').inner_text() == 'row 1 of Find'
    (label,) = (k for k, h in manager.headers().items() if h.title == 'Chain')
    assert list(manager.batch(label).table().index) == ['2']


def test_new_batch_of_a_placeholder_opens_the_form_with_its_workflow_source_and_read(
    chained: Any,
) -> None:
    page = chained
    expand(page)
    pill(page, '+ Plain').click()
    panel = page.inner_text('#network-panel .panel-info').split('\n')

    page.click('#network-panel button:text-is("New batch…")')

    page.wait_for_selector('#new-rows:has-text("The batch gets 1 row;")')
    chosen = [
        page.inner_text(f'{select} option:checked')
        for select in ['#new-spec', '#new-source', '#new-upstream-find']
    ]
    assert panel == ['+ Plain', 'not made yet', 'Rows from', 'offset-by of Find']
    assert chosen == ['Plain', 'from offset-by', 'Find']
    assert page.is_visible('#network:not(.expanded)')
    assert page.is_visible('#view-batches')


def test_new_batch_of_a_placeholder_adds_no_entry_to_the_history_if_the_sources_fail(
    chained: Any,
) -> None:
    page = chained
    expand(page)
    pill(page, '+ Plain').click()
    entries = page.evaluate('history.length')
    page.route('**/api/sources', lambda route: route.fulfill(status=500))

    page.click('#network-panel button:text-is("New batch…")')

    page.wait_for_selector('#message:has-text("The server answered 500.")')
    assert page.evaluate('history.length') == entries
    assert page.is_visible('#view-rows')
    assert page.is_hidden('#new-batch')
    assert len(page.errors) == 1
    page.errors.clear()


def test_new_batch_of_a_placeholder_chooses_the_batch_that_the_placeholder_reads(
    chained: Any, manager: BatchManager
) -> None:
    Intake(manager, sources=CHAINED).create(
        FIND.name, title='Find 2', source='samples', label='find-2'
    )
    page = chained
    expand(page)
    after = '#network .net-node.placeholder:has(.net-detail:text-is("after Find 2"))'

    page.click(after)
    page.click('#network-panel button:text-is("New batch…")')

    page.wait_for_selector(
        '#new-upstream-find option:checked:text-is("Find 2")', state='attached'
    )


def test_new_batch_of_a_placeholder_opens_with_the_source_that_it_states_now(
    chained: Any,
) -> None:
    page = chained
    expand(page)
    pill(page, '+ Plain').click()
    page.wait_for_selector('#network-panel .fact:has-text("offset-by")')

    # The server chooses the source anew with each count.
    def other_source(route: Any) -> None:
        response = route.fetch()
        counts = response.json()
        for placeholder in counts['placeholders']:
            placeholder.update(source='pairs', read=None)
        route.fulfill(response=response, json=counts)

    page.route('**/api/batches/counts', other_source)
    page.wait_for_selector('#network-panel .fact:has-text("pairs")')
    page.click('#network-panel button:text-is("New batch…")')

    page.wait_for_selector('#new-batch:not([hidden])')
    assert page.inner_text('#new-source option:checked') == 'from pairs'
    page.unroute_all(behavior='wait')  # a count may be on its way


def test_a_placeholder_states_below_its_workflow_the_batch_that_it_would_read(
    chained: Any,
) -> None:
    detail = pill(chained, '+ Plain').locator('.net-detail')

    expand(chained)

    assert detail.inner_text() == 'after Find'


def new_batch_of_placeholder(page: Any) -> None:
    """Open "New batch…" of the placeholder "+ Plain" from the rows of Find."""
    expand(page)
    pill(page, '+ Plain').click()
    page.click('#network-panel button:text-is("New batch…")')
    page.wait_for_selector('#new-batch:not([hidden])')


def test_cancel_after_new_batch_of_a_placeholder_returns_to_the_rows(
    chained: Any,
) -> None:
    new_batch_of_placeholder(chained)

    chained.click('#new-batch [data-cancel]')

    chained.wait_for_selector('#view-rows')
    assert chained.is_hidden('#new-batch')


def test_back_after_new_batch_of_a_placeholder_returns_to_the_rows(
    chained: Any,
) -> None:
    new_batch_of_placeholder(chained)

    chained.go_back()

    chained.wait_for_selector('#view-rows')
    assert chained.url.endswith('/batches/find/')
    assert chained.is_hidden('#new-batch')


def test_back_from_a_batch_made_from_a_placeholder_returns_to_the_rows(
    chained: Any,
) -> None:
    new_batch_of_placeholder(chained)
    chained.fill('#new-title', 'Chain')
    chained.click('#new-batch [type=submit]')
    shows(chained, 'Chain')

    chained.go_back()

    shows(chained, 'Find')
    assert chained.url.endswith('/batches/find/')
    assert chained.is_visible('#view-rows')


def test_the_form_offers_the_settings_of_the_batch_shown_only_for_its_workflow(
    chained: Any,
) -> None:
    new_batch_of_placeholder(chained)
    plain = chained.is_visible('#new-settings')

    chained.select_option('#new-spec', label='Find')

    assert not plain
    assert chained.inner_text('#new-like') == 'Start with the settings of Find'


def test_the_tooltip_of_a_cell_of_an_output_has_its_label(
    chained: Any, manager: BatchManager
) -> None:
    make_chain(chained)
    record = manager.batch('find').state()['1'].record
    assert record is not None

    cell(chained, 'sds', 'offset').hover()

    chained.wait_for_selector('.tabulator-tooltip')
    label, outputs = chained.inner_text('.tabulator-tooltip').split('\n')
    assert label.startswith('row 1 of Find: Offset (')
    assert outputs == f'{record.id}.offset'


def test_the_row_tab_shows_a_cell_of_an_output_as_the_grid_with_its_label_as_title(
    chained: Any,
) -> None:
    make_chain(chained)
    select(chained, 'sds')
    chained.click('[data-tab=row]')

    shown = chained.locator('#tab-row dt:text-is("Offset") + dd')
    shown.wait_for()

    assert shown.inner_text().split('\n')[0] == 'row 1 of Find'
    assert (shown.get_attribute('title') or '').startswith('row 1 of Find: Offset (')


def test_an_output_of_a_row_with_a_newer_result_shows_the_time_of_its_record(
    chained: Any, manager: BatchManager
) -> None:
    make_chain(chained)
    record = manager.batch('find').state()['1'].record
    assert record is not None

    reduce_again(manager, 'find', '1')

    old = f'row 1 of Find ({record.created.astimezone():%H:%M})'
    cell(chained, 'sds', 'offset').locator(f'.text:text-is("{old}")').wait_for()


def test_a_row_whose_record_read_has_a_newer_result_is_marked(
    chained: Any, manager: BatchManager
) -> None:
    make_chain(chained)

    reduce_again(manager, 'find', '1')

    row = chained.locator('#rows .tabulator-row', has_text='sds')
    row.locator('.status .newer').wait_for()
    select(chained, 'sds')
    chained.click('[data-tab=row]')
    chained.wait_for_selector('#tab-row .reason.newer:has-text("row 1 of Find")')


def test_a_row_replaced_from_the_runs_after_a_newer_result_is_outdated(
    chained: Any, manager: BatchManager
) -> None:
    make_chain(chained)
    chained.click('#reduce')
    chained.wait_for_selector('.chip.st-done')
    reduce_again(manager, 'find', '1')
    chained.wait_for_selector('#rows .status .newer')

    add_rows(chained, '#replace-rows-open')
    chained.check('#replace-rows-list input[aria-label=sds]')
    chained.click('#replace-rows [value=replace]')

    chained.wait_for_selector('#rows .pill.st-outdated')
    assert chained.locator('#rows .status .newer').count() == 0


def test_a_column_made_a_setting_and_a_column_again_keeps_its_cell_editors(
    page: Any, batch: Batch
) -> None:
    cell(page, 'sds', 'thickness').click()
    editor(page).fill('2.5')
    editor(page).press('Enter')
    cell(page, 'sds', 'thickness').filter(has_text='2.5').wait_for()

    header = page.locator('.tabulator-col[tabulator-field="cells.thickness.value"]')
    header.locator('.tabulator-header-popup-button').click()
    page.click('.tabulator-menu-item:has-text("Make this a setting")')
    page.check('#setting-values label:has-text("2.5") input')
    page.click('#make-setting [value=make]')
    page.click('[data-tab=settings]')
    page.click(
        '#settings h3:has-text("Thickness") button:text-is("Make this a column")'
    )

    # An empty cell shows the setting that it takes, in grey.
    cell(page, 'water', 'thickness').locator('.muted', has_text='2.5').wait_for()
    page.locator('#settings h3:has-text("Thickness") .column-note').wait_for()
    cell(page, 'water', 'thickness').click()
    editor(page).fill('3')
    editor(page).press('Enter')
    cell(page, 'water', 'thickness').filter(has_text='3').wait_for()
    assert batch.table()['thickness'].isna().tolist() == [False, True, True]
    assert (batch.table().loc['1', 'thickness'], batch.settings['thickness']) == (
        3.0,
        2.5,
    )


def test_an_empty_cell_shows_the_run_number_of_the_setting_and_edits_from_its_label(
    browser: Any, manager: BatchManager, fake: FakeFiles
) -> None:
    one, two = (fake.measure(n, float(n), role='sample') for n in (1, 2))
    setting, filled = (fake.measure(n, 1.0, role='transmission') for n in (1001, 1002))
    table = pd.DataFrame(
        {
            'name': ['water', 'sds'],
            'sample': [str(one), str(two)],
            'transmission': [None, str(filled)],
        },
        index=pd.Index(['1', '2']),
    )
    settings = {'transmission': setting}
    made = manager.create(STAGED.name, title='T', table=table, settings=settings)
    with serve(create_app(Pages(Intake(manager, sources=SOURCES)))) as root:
        page = watched(browser)
        page.goto(f'{root}batches/{made.label}/')
        page.wait_for_selector('#rows .tabulator-row')

        empty = cell(page, 'water', 'transmission')
        shown = (empty.inner_text(), cell(page, 'sds', 'transmission').inner_text())
        empty.click()
        start = editor(page).input_value()
        editor(page).press('Escape')
        page.close()

    assert shown == ('1001', '1002')
    assert start.startswith('run 1001')
    assert page.errors == []


def test_a_column_that_the_source_fills_has_no_setting_and_another_goes_to_default(
    page: Any, batch: Batch
) -> None:
    field = '#settings input[data-path=\'["thickness"]\']'
    page.click('[data-tab=settings]')
    page.fill(field, '2.5')
    page.press(field, 'Tab')
    page.click('#settings-apply')
    page.wait_for_selector('#draft:not(.changed)')
    cell(page, 'water', 'thickness').locator('.muted', has_text='2.5').wait_for()

    page.click('#settings h3:has-text("Thickness") button:text-is("Default")')
    page.wait_for_selector('#draft.changed')
    page.click('#settings-apply')
    page.wait_for_selector('#draft:not(.changed)')

    assert page.locator('#settings h3:has-text("Transmission")').count() == 0
    assert page.locator('#settings h3:has-text("Sample")').count() == 0
    assert page.input_value(field) == '1'
    assert batch.settings['thickness'] == 1.0  # the default, as the form starts


@pytest.fixture
def no_batch(browser: Any, pages: Pages, sample: Measure) -> Iterator[Any]:
    """The page at the root of a workspace without a batch."""
    sample(1, 'water')
    with serve(create_app(pages)) as url:
        page = watched(browser)
        page.goto(url)
        page.wait_for_selector('#new-batch:not([hidden])')
        yield page
        page.close()
    assert page.errors == []


def test_the_root_without_a_batch_shows_the_batches_and_makes_one(
    no_batch: Any, manager: BatchManager
) -> None:
    assert no_batch.is_hidden('.right')
    assert no_batch.is_hidden('#network')

    fill_new_batch(no_batch, 'First')
    no_batch.click('#new-batch [type=submit]')

    no_batch.wait_for_selector('#rows .tabulator-row:has-text("water")')
    (label,) = manager.headers()
    assert no_batch.url.endswith(f'/batches/{label}/')


# The demo's workspace: batches that read batches, and unmet needs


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


def href(page: Any, title: str) -> str:
    """The URL of the page of the batch ``title``, as the list of batches links it."""
    return page.locator(f'#batches td:first-child a:text-is("{title}")').get_attribute(
        'href'
    )


def new_batch_of(page: Any, title: str) -> None:
    """Open the form "New batch" of the Batches view for the workflow ``title``."""
    page.click('#new-batch-open')
    page.wait_for_selector('#new-batch:not([hidden])')
    page.select_option('#new-spec', label=title)


def test_the_batches_view_holds_the_toolbar_and_the_list_of_batches(
    demo_page: Any,
) -> None:
    shown = demo_page.eval_on_selector_all(
        '#view-batches > *',
        'parts => parts.filter((p) => !p.hidden).map((p) => p.className)',
    )

    assert shown == ['toolbar', 'list']
    assert demo_page.inner_text('#view-batches .toolbar h2') == 'Demo'


def test_a_batch_links_to_the_batch_that_its_source_reads(demo_page: Any) -> None:
    listed = demo_page.locator('#batches tbody tr', has_text='Subtracted')
    assert listed.locator('.rows-from').inner_text() == 'subtracted of Runs and I(Q)'
    to_batch(demo_page, 'Subtracted')
    demo_page.click('[data-tab=batch]')
    from_runs_and_iofq = 'Rows from\nsubtracted of Runs and I(Q)'
    assert from_runs_and_iofq in demo_page.inner_text('#batch-fixed')

    demo_page.click('#batch-fixed a:text-is("I(Q)")')

    shows(demo_page, 'I(Q)')
    assert 'Rows from\nmeasured-runs of Runs' in demo_page.inner_text('#batch-fixed')


def test_the_list_states_a_batch_read_that_was_removed(demo_page: Any) -> None:
    assert demo_page.request.post(f'{href(demo_page, "I(Q)")}api/batch/remove').ok

    listed = demo_page.locator('#batches tbody tr', has_text='Subtracted')
    said = listed.locator('.rows-from')
    said.filter(has_text='a removed batch').wait_for()

    assert said.inner_text() == 'subtracted of Runs and a removed batch'


def test_a_click_on_a_note_cell_offers_the_values_of_its_field_and_writes_one(
    demo_page: Any,
) -> None:
    to_batch(demo_page, 'Runs')
    header = demo_page.locator('.tabulator-col[tabulator-field="cells.sample.value"]')
    role = cell(demo_page, '60302', 'role')

    role.click()
    offered = demo_page.locator('.choices [role=option]').all_inner_texts()
    demo_page.locator('.choices [role=option]', has_text='background').click()

    role.filter(has_text='background').wait_for()
    assert offered == ['sample', 'transmission', 'background']
    assert header.inner_text() == 'Sample name'
    demo_page.reload()
    role.filter(has_text='background').wait_for()


def test_a_batch_whose_source_reads_no_batch_is_listed_with_its_source(
    browser: Any, manager: BatchManager, sample: Measure
) -> None:
    sample(1, 'water')
    intake = Intake(manager, sources=CHAINED)
    intake.create(FIND.name, title='Find', source='samples', label='find')
    with serve(create_app(Pages(intake))) as root:
        page = watched(browser)
        page.goto(f'{root}batches/find/')
        page.wait_for_selector('#rows .tabulator-row')
        page.click('[data-view=batches]')
        page.wait_for_selector('#batches tbody tr:has-text("Find")')

        assert page.inner_text('#batches .rows-from') == 'samples'
        page.close()
    assert page.errors == []


def test_the_form_offers_a_batch_for_each_that_the_source_reads(
    demo_page: Any,
) -> None:
    new_batch_of(demo_page, 'Subtract the can')

    assert demo_page.locator('#new-reads label').all_inner_texts() == [
        'Reads runs',
        'Reads iofq',
    ]
    assert demo_page.inner_text('#new-upstream-runs option:checked') == 'Runs'
    assert demo_page.inner_text('#new-upstream-iofq option:checked') == 'I(Q)'


def test_the_form_says_which_batch_to_make_first_when_there_is_none(
    demo_page: Any,
) -> None:
    assert demo_page.request.post(f'{href(demo_page, "I(Q)")}api/batch/remove').ok
    demo_page.reload()
    demo_page.wait_for_selector('#batches tbody tr')

    new_batch_of(demo_page, 'Subtract the can')

    hint = demo_page.locator('#new-reads .field', has_text='Reads iofq')
    assert 'there is none. Make one first.' in hint.inner_text()


def test_without_a_source_the_required_references_are_columns_of_the_batch(
    demo_page: Any,
) -> None:
    new_batch_of(demo_page, 'Subtract the can')
    demo_page.select_option('#new-source', label='none: no rows')
    demo_page.fill('#new-title', 'By hand')

    ticked = demo_page.locator('#new-columns input:checked')
    assert ticked.evaluate_all('boxes => boxes.map(b => b.value)') == [
        'sample',
        'background',
    ]
    demo_page.click('#new-batch [type=submit]')
    demo_page.wait_for_selector(f'{SHOWN}:has-text("By hand")')
    shown = demo_page.request.get(f'{demo_page.url}api/state').json()
    assert [c['name'] for c in shown['columns']] == ['sample', 'background']


def test_the_form_states_the_unmet_needs_of_the_workflow_chosen_until_a_row_is_done(
    demo_page: Any,
) -> None:
    unmet = demo_page.locator('#new-unmet li')
    new_batch_of(demo_page, 'I(Q) demo')
    demo_page.select_option('#new-spec', label='Subtract the can')
    unmet.first.wait_for()
    said = unmet.all_inner_texts()
    link = unmet.locator('a').get_attribute('href')
    demo_page.select_option('#new-spec', label='I(Q) demo')
    unmet.first.wait_for(state='detached')

    reduce = demo_page.request.post(f'{href(demo_page, "I(Q)")}api/reduce', data={})
    demo_page.select_option('#new-spec', label='Subtract the can')

    assert reduce.ok
    assert said == ['Sample I(Q), Can I(Q): no row of I(Q) has a result yet.']
    assert link == href(demo_page, 'I(Q)')
    unmet.first.wait_for(state='detached')


def test_the_panel_of_a_batch_and_of_a_placeholder_states_the_unmet_needs(
    demo_page: Any,
) -> None:
    # A second batch of the runs, which no batch of Subtract the can reads.
    second = {'spec': 'demo-run', 'title': 'Runs 2', 'source': 'runs'}
    assert demo_page.request.post(
        f'{href(demo_page, "Runs")}api/batches', data=second
    ).ok
    unmet = '#network-panel .unmet li'
    to_batch(demo_page, 'Subtracted')
    expand(demo_page)
    of_batch = demo_page.locator(unmet).all_inner_texts()

    pill(demo_page, '+ Subtract the can').click()

    demo_page.wait_for_selector('#network-panel h2:text-is("+ Subtract the can")')
    assert of_batch == ['Sample I(Q), Can I(Q): no row of I(Q) has a result yet.']
    assert demo_page.locator(unmet).all_inner_texts() == of_batch


def test_a_link_in_an_unmet_need_of_the_panel_collapses_the_network_and_shows_it(
    demo_page: Any,
) -> None:
    to_batch(demo_page, 'Subtracted')
    expand(demo_page)
    demo_page.evaluate(KEEP)

    demo_page.click('#network-panel .unmet a:text-is("I(Q)")')

    shows(demo_page, 'I(Q)')
    assert demo_page.is_visible('#network:not(.expanded)')
    assert demo_page.url == href(demo_page, 'I(Q)')
    assert demo_page.evaluate(KEPT)


def test_a_link_in_an_unmet_need_of_the_form_shows_the_batch_in_place(
    demo_page: Any,
) -> None:
    new_batch_of(demo_page, 'Subtract the can')
    demo_page.evaluate(KEEP)

    demo_page.click('#new-unmet a:text-is("I(Q)")')

    shows(demo_page, 'I(Q)')
    assert demo_page.is_visible('#view-rows')
    assert demo_page.url == href(demo_page, 'I(Q)')
    assert demo_page.evaluate(KEPT)


def test_a_focused_link_in_an_unmet_need_of_the_form_keeps_the_focus_while_it_counts(
    demo_page: Any,
) -> None:
    new_batch_of(demo_page, 'Subtract the can')
    demo_page.focus('#new-unmet a')

    with demo_page.expect_response('**/api/batches/counts'):
        pass
    demo_page.wait_for_timeout(100)

    assert demo_page.evaluate('document.activeElement.closest("#new-unmet") !== null')


def test_an_unmet_need_states_why_no_batch_gives_it(demo_page: Any) -> None:
    needs = [
        {'params': ['Masks'], 'givers': [], 'batches': []},
        {
            'params': ['Sample I(Q)', 'Can I(Q)'],
            'givers': ['I(Q) demo', 'Create'],
            'batches': [],
        },
        {
            'params': ['Centre'],
            'givers': ['Centre'],
            'batches': [
                {'label': 'a', 'title': 'Morning'},
                {'label': 'b', 'title': 'Noon'},
            ],
        },
    ]

    def unmet(route: Any) -> None:
        response = route.fetch()
        route.fulfill(
            response=response,
            json={**response.json(), 'unmet': {'demo-subtract': needs}},
        )

    demo_page.route('**/api/batches/counts', unmet)
    new_batch_of(demo_page, 'Subtract the can')
    lines = demo_page.locator('#new-unmet li')
    lines.nth(2).wait_for()

    assert lines.all_inner_texts() == [
        'Masks: no workflow here gives it.',
        'Sample I(Q), Can I(Q): needs a batch of I(Q) demo or Create.',
        'Centre: no row of Morning or Noon has a result yet.',
    ]
    assert lines.locator('a').all_inner_texts() == ['Morning', 'Noon']


def test_a_batch_that_cannot_be_shown_says_why_and_shows_the_list(
    browser: Any,
    client: Client,
    refusing: Refusing,
    sample: Measure,
) -> None:
    sample(1, 'water')
    first = BatchManager(client, definitions=refusing)
    first.create(STAGED.name, title='Good', table=toys.rows(client), label='good')
    first.create(STAGED.name, title='Broken', label='broken')
    refusing.save(TABLE.key('broken'), {'nonsense': 1})
    manager = BatchManager(client, definitions=refusing)
    pages = Pages(Intake(manager, sources=SOURCES))
    with serve(create_app(pages)) as url:
        page = watched(browser)
        page.goto(f'{url}batches/broken/')

        page.wait_for_selector('#message:has-text("Cannot show broken: ")')
        page.wait_for_selector('#batches tbody tr:has-text("Good")')
        assert len(page.errors) == 1
        assert 'status of 422' in page.errors[0]
        page.errors.clear()
        page.click('#batches a:text-is("Good")')
        page.wait_for_selector('#rows .tabulator-row:has-text("water")')
        page.close()
    assert page.errors == []


# The tab "Batch"


def test_the_tab_batch_starts_with_the_title_and_ends_with_the_removal(
    page: Any,
) -> None:
    page.click('[data-tab=batch]')

    assert page.locator('#tab-batch h3').all_inner_texts() == [
        'Title and description',
        'About this batch',
        'Outputs',
        'Remove',
    ]


def test_a_person_saves_a_title_and_a_description(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-tab=batch]')
    assert 'Staged' in page.inner_text('#batch-fixed')

    page.fill('#batch-title', 'Morning')
    page.fill('#batch-description', '1 mm cells')
    page.click('#batch-form [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Morning")')
    assert manager.headers()['scan'] == Header('Morning', '1 mm cells')


def test_a_title_typed_and_not_saved_stays_while_rows_arrive(
    page: Any, batch: Batch, sample: Measure, client: Client
) -> None:
    page.click('[data-tab=batch]')
    page.fill('#batch-title', 'Typed')

    sample(4, 'r4')
    batch.set_table(toys.rows(client))

    page.wait_for_selector('#rows .tabulator-row:has-text("r4")')
    assert page.input_value('#batch-title') == 'Typed'


def test_the_tab_batch_states_a_header_changed_elsewhere(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-tab=batch]')

    manager.change('scan', title='Morning', description='Changed')

    page.wait_for_function("document.querySelector('#batch-title').value === 'Morning'")
    assert page.input_value('#batch-description') == 'Changed'


def test_a_refused_header_shows_at_the_form_and_changes_nothing(
    page: Any, manager: BatchManager
) -> None:
    page.click('[data-tab=batch]')

    page.fill('#batch-title', ' ')
    page.click('#batch-form [type=submit]')

    page.wait_for_selector('#batch-problem:has-text("a title that is not empty")')
    assert page.is_hidden('#message')
    assert manager.headers()['scan'].title == 'Scan'
    assert len(page.errors) == 1
    assert 'status of 422' in page.errors[0]
    page.errors.clear()


def test_remove_goes_to_another_batch_then_to_the_root_without_one(
    page: Any, manager: BatchManager, intake: Intake
) -> None:
    intake.create(STAGED.name, title='Other', source='pairs', label='other')
    page.on('dialog', lambda dialog: dialog.accept())
    page.click('[data-tab=batch]')

    page.click('#remove-batch')
    page.wait_for_selector(f'{SHOWN}:has-text("Other")')
    assert page.url.endswith('/batches/other/')
    page.click('[data-tab=batch]')
    page.click('#remove-batch')

    page.wait_for_selector('#new-batch:not([hidden])')
    page.wait_for_selector('#toast:has-text("Removed Other.")')
    assert manager.headers() == {}
    assert page.is_hidden('.right')
    # A poll on its way while the batch is removed answers 404.
    assert all('status of 404' in e for e in page.errors)
    page.errors.clear()


def test_clear_outputs_of_the_selected_rows_asks_first_and_shows_them_cleared(
    page: Any, url: str, client: Client
) -> None:
    reduce_rows(page, url, client, '1', '2')
    asked = []
    page.on('dialog', lambda dialog: asked.append(dialog.message) or dialog.accept())
    select(page, 'water')

    page.click('#clear')

    page.wait_for_selector('.chip.st-cleared .n:text-is("1")')
    page.wait_for_selector('#toast:has-text("Cleared the outputs of 1 row.")')
    assert asked == [
        'Clear the outputs of the 1 row selected, to free disk space? The records '
        'stay, and a reduction of the same rows computes the outputs again. Rows '
        'of other batches that read these outputs must then be pointed to the new '
        'results.'
    ]


def test_clear_outputs_on_the_tab_batch_clears_every_row(
    page: Any, url: str, client: Client
) -> None:
    reduce_rows(page, url, client, '1', '2')
    page.once('dialog', lambda dialog: dialog.accept())
    page.click('[data-tab=batch]')

    page.click('#clear-batch')

    page.wait_for_selector('.chip.st-cleared .n:text-is("2")')
    page.wait_for_selector('#toast:has-text("Cleared the outputs of the batch.")')


def test_clear_all_outputs_on_the_list_of_batches_clears_the_batch_shown(
    page: Any, url: str, client: Client
) -> None:
    reduce_rows(page, url, client, '1')
    page.once('dialog', lambda dialog: dialog.accept())
    page.click('[data-view=batches]')

    page.click('#clear-all')

    page.wait_for_selector('#toast:has-text("Cleared the outputs of every batch.")')
    page.wait_for_selector('#batches .pill.st-cleared:has-text("1 cleared")')
    assert client.cleared(client.records()) == [True]


def test_remove_with_its_outputs_ticked_clears_them(
    page: Any, url: str, client: Client, manager: BatchManager
) -> None:
    reduce_rows(page, url, client, '1')
    page.on('dialog', lambda dialog: dialog.accept())
    page.click('[data-tab=batch]')
    page.check('#remove-clear')

    page.click('#remove-batch')

    page.wait_for_selector('#toast:has-text("Removed Scan and cleared its outputs.")')
    assert manager.headers() == {}
    assert client.cleared(client.records()) == [True]
    assert all('status of 404' in e for e in page.errors)
    page.errors.clear()


def test_another_page_of_a_removed_batch_shows_why_and_the_list(
    page: Any, pages: Pages, intake: Intake
) -> None:
    intake.create(STAGED.name, title='Other', source='pairs', label='other')

    pages.remove('scan')

    page.wait_for_selector('#message:has-text("There is no batch scan.")')
    page.wait_for_selector('#batches tbody tr:has-text("Other")')
    assert page.is_hidden('.right')
    assert page.is_hidden('#new-batch')
    assert all('status of 404' in e for e in page.errors)
    page.errors.clear()


# Export batches


def label_of(pages: Pages, title: str) -> str:
    """The label of the batch titled ``title``."""
    (label,) = [
        label for label, h in pages.intake.manager.headers().items() if h.title == title
    ]
    return label


@contextmanager
def exporting_demo(
    browser: Any, folder: Path, catalogue: Callable[[str], Any] | None
) -> Iterator[Any]:
    """
    The page of the batch "Runs" of the demo in ``folder``, its rows done, with
    the catalogue ``catalogue``. ``page.pages`` are its pages.
    """
    client, definitions, header, bound = demo.open_demo(
        folder, samples=2, catalogue=catalogue
    )
    with client:
        pages = pages_of(demo.DEMO_APP, client, definitions, header, bound)
        runs = label_of(pages, 'Runs')
        batch = pages.intake.manager.batch(runs)
        client.wait(list(batch.reduce(list(batch.table().index)).values()))
        with serve(create_app(pages)) as root:
            page = watched(browser)
            page.pages = pages
            page.goto(f'{root}batches/{runs}/')
            page.wait_for_selector('#rows .tabulator-row')
            yield page
            page.close()
    assert page.errors == []


@pytest.fixture
def exporting(browser: Any, tmp_path: Path) -> Iterator[Any]:
    """The page of "Runs" of the demo, with a fake catalogue that knows the PI."""
    with exporting_demo(
        browser, tmp_path, functools.cache(demo.fake_catalogue)
    ) as page:
        yield page


PLUS_EXPORT = '#network .net-node[data-key="+export"]'
"""The placeholder "+ Export" after the batch shown."""


def export_methods(page: Any) -> list[str]:
    """Open the menu of "+ Export" of the batch shown; the methods that it offers."""
    page.click(PLUS_EXPORT)
    page.click('#network-panel .export-menu .menu-button')
    return page.locator('#network-panel [data-export]').all_inner_texts()


def export_by_menu(page: Any, method: str) -> None:
    """Make an export batch of the batch shown by "+ Export", by ``method``."""
    export_methods(page)
    page.click(f'#network-panel [data-export={method}]')


def test_the_placeholder_export_after_the_batch_shown_makes_an_export_and_shows_it(
    exporting: Any,
) -> None:
    page = exporting
    collapsed = seen(page)
    export_by_menu(page, 'files')

    shows(page, 'Files export')
    assert collapsed == ['Runs', 'I(Q)', 'Subtracted', '+ Export']
    assert seen(page) == ['Runs', 'Files export']
    assert page.is_visible('#network:not(.expanded)')
    assert page.inner_text('[data-tab=result][aria-selected=true]') == 'Result'


def test_the_export_batches_are_pills_after_all_others_with_their_rows_done_of_all(
    exporting: Any,
) -> None:
    page = exporting
    exported_by_menu(page, 'files')
    done = page.inner_text('.chip.st-done .n')
    exports_of_iofq(page, ['catalogue'])
    expand(page)

    counts = {
        title: pill(page, title).locator('.n').inner_text()
        for title in ['Files export', 'SciCat export']
    }
    lefts = page.eval_on_selector_all(
        '#network .net-node', 'ns => ns.map((n) => n.offsetLeft)'
    )
    exports = [
        pill(page, title).evaluate('n => n.offsetLeft')
        for title in ['Files export', 'SciCat export']
    ]

    assert counts == {'Files export': f'{done}/{done}', 'SciCat export': '0/0'}
    assert exports == [max(lefts)] * 2


def test_a_pill_states_the_summary_of_its_batch_and_an_export_the_batch_it_reads(
    exporting: Any,
) -> None:
    page = exporting
    exported_by_menu(page, 'files')

    details = {
        title: pill(page, title).locator('.net-detail').inner_text()
        for title in ['Runs', 'Files export']
    }

    assert details['Runs'].startswith('runs 6030')
    assert details['Files export'] == 'of Runs'


def test_an_export_batch_is_no_step_of_the_chain_downstream(exporting: Any) -> None:
    page = exporting
    runs = page.url.rstrip('/').rsplit('/', 1)[-1]

    page.pages.export(runs, 'files')

    pill(page, 'Files export').wait_for(state='attached')
    assert seen(page) == ['Runs', 'I(Q)', 'Subtracted', '+ Export']


def test_collapsed_an_export_batch_shows_its_arrow_past_columns_without_a_pill_there(
    exporting: Any,
) -> None:
    page = exporting
    export_by_menu(page, 'files')
    shows(page, 'Files export')

    # Between Runs and Files export lie the columns of I(Q) and Subtracted,
    # whose pills are in the rows below.
    arrow = page.locator('#network path.chain')
    bottom = arrow.evaluate('p => p.getBBox().y + p.getBBox().height')
    height = page.locator('#network').bounding_box()['height']

    assert seen(page) == ['Runs', 'Files export']
    assert arrow.evaluate('p => getComputedStyle(p).visibility') == 'visible'
    assert bottom < height


def test_the_dashed_arrow_to_export_starts_at_the_batch_shown(exporting: Any) -> None:
    page = exporting
    expand(page)

    start = page.eval_on_selector_all('#network path.dashed', STARTS)

    assert start == [True]


STARTS = """paths => paths.map((path) => {
  const {x, y} = path.getPointAtLength(0);
  const shown = document.querySelector('#network .net-node.shown');
  const [left, bottom] = [shown.offsetLeft, shown.offsetTop + shown.offsetHeight];
  return left < x && x < left + shown.offsetWidth && Math.abs(y - bottom) < 1;
})"""
"""Whether each path starts at the bottom of the pill of the batch shown."""


def test_the_panel_offers_export_for_the_batch_shown_only(exporting: Any) -> None:
    page = exporting
    expand(page)
    menus = page.locator('#network-panel .export-menu')
    shown = menus.count()

    pill(page, 'I(Q)').click()

    page.wait_for_selector('#network-panel h2:text-is("I(Q)")')
    assert (shown, menus.count()) == (1, 0)


def test_the_export_menu_stays_open_while_the_facts_change_and_escape_closes_it_first(
    exporting: Any,
) -> None:
    page = exporting
    export_methods(page)
    menu = '#network-panel .export-menu'

    page.pages.intake.manager.change(label_of(page.pages, 'Runs'), title='Morning')

    page.wait_for_selector('#network-panel .fact:has-text("Morning")')
    assert page.is_visible(f'{menu} .menu-items')
    assert page.evaluate(f'document.activeElement.matches("{menu} .menu-button")')
    page.keyboard.press('Escape')
    page.wait_for_selector(f'{menu} .menu-items', state='hidden')
    assert page.is_visible('#network.expanded')
    page.keyboard.press('Escape')
    page.wait_for_selector('#network:not(.expanded)')
    assert page.evaluate('document.activeElement.matches(".net-node.shown")')


def test_the_button_of_an_export_batch_and_its_menu_say_export(
    exporting: Any,
) -> None:
    page = exporting
    export_by_menu(page, 'files')
    shows(page, 'Files export')
    page.wait_for_selector('#reduce:not([disabled])')
    button = page.inner_text('#reduce .label')
    page.click('#reduce-more')
    entries = page.locator('#reduce-split [data-reduce]').all_inner_texts()
    page.click('#reduce-more')
    page.click('[data-tab=row]')
    hint = page.inner_text('#tab-row')

    assert button.startswith('Export ')
    assert [entry.split(' ')[0] for entry in entries] == ['Export'] * 4
    assert hint == 'Select a row to see what it was exported with, or why it failed.'


def exported_by_menu(page: Any, method: str) -> None:
    """
    Make an export batch of the batch shown by ``method``, and export its rows,
    with a yes to the question before an export to SciCat.
    """
    export_by_menu(page, method)
    page.wait_for_selector(PLUS_EXPORT, state='detached')
    page.wait_for_selector('#reduce:not([disabled])')
    if method == 'catalogue':
        page.once('dialog', lambda dialog: dialog.accept())
    page.click('#reduce')
    page.wait_for_selector('#reduce .label:has-text("Nothing left to export")')


def test_a_catalogue_export_shows_the_dataset_of_each_row_after_its_status(
    exporting: Any,
) -> None:
    page = exporting
    exported_by_menu(page, 'catalogue')
    page.wait_for_selector('#rows .tabulator-cell[tabulator-field="outputs.pid"]')

    titles = page.locator('#rows .tabulator-col-title').all_inner_texts()
    pids = page.locator(
        '#rows .tabulator-cell[tabulator-field="outputs.pid"]'
    ).all_inner_texts()

    assert titles[titles.index('Status') + 1] == 'Dataset'
    assert 'Name' in titles
    assert 'Row' not in titles
    assert pids
    assert all(pid.startswith('pid:') for pid in pids)


def test_an_export_to_scicat_asks_first_and_exports_nothing_without_a_yes(
    exporting: Any,
) -> None:
    page = exporting
    export_by_menu(page, 'catalogue')
    shows(page, 'SciCat export')
    page.wait_for_selector('#reduce:not([disabled])')
    remaining = page.inner_text('#n-remaining')
    asked: list[str] = []
    page.on('dialog', lambda dialog: (asked.append(dialog.message), dialog.dismiss()))

    page.click('#reduce')
    page.click('#reduce-more')
    page.click('[data-reduce=remaining]')
    page.click('#follow')

    assert (
        asked[:2]
        == [
            f'Export {remaining} rows to SciCat? A dataset cannot be removed from this '
            'page.'
        ]
        * 2
    )
    assert asked[2].endswith(
        'its rows not exported yet and the rows that arrive are exported to SciCat. '
        'A dataset cannot be removed from this page.'
    )
    assert page.inner_text('#reduce .label').startswith('Export ')
    assert page.pages.intake.manager.client.records(label=page_label(page)) == []


def test_a_files_export_asks_nothing_before_it_exports(exporting: Any) -> None:
    page = exporting
    asked: list[str] = []
    page.on('dialog', lambda dialog: (asked.append(dialog.message), dialog.dismiss()))

    exported_by_menu(page, 'files')

    assert asked == []


def page_label(page: Any) -> str:
    """The label of the batch shown, from the URL."""
    return page.url.rstrip('/').rsplit('/', 1)[-1]


def test_the_result_tab_of_a_files_export_lists_the_files_of_the_row(
    exporting: Any,
) -> None:
    page = exporting
    exported_by_menu(page, 'files')
    first = page.locator('#rows .tabulator-row').first
    said = first.locator('.tabulator-cell[tabulator-field=name]').inner_text()
    first.locator('input').click()
    page.wait_for_selector(f'#plot-title:text-is("{said}")')

    terms = page.locator('#plot-outputs dt').all_inner_texts()
    files = page.locator('#plot-outputs dd').nth(1).inner_text().split('\n')

    assert page.inner_text('#plot-title') == said
    assert terms == ['Folder', 'Files']
    assert '_record.json' in files


def downloaded(page: Any, entry: str) -> list[str]:
    """The folders in the zip that the entry ``entry`` of the menu Files saves."""
    page.click('#files .menu-button')
    with page.expect_download() as saved:
        page.click(f'#results-downloads button:has-text("{entry}")')
    names = zipfile.ZipFile(saved.value.path()).namelist()
    return sorted({n.split('/')[1] for n in names} - {'results.csv'})


def test_the_files_menu_downloads_the_results_of_every_row_done(
    exporting: Any,
) -> None:
    page = exporting
    keys = page.locator('#rows .tabulator-cell[tabulator-field=name]').all_inner_texts()
    page.click('#files .menu-button')
    entries = page.locator('#results-downloads button').all_inner_texts()
    page.click('#files .menu-button')

    assert entries == [f'Download results as scipp HDF5\n{len(keys)} all']
    assert downloaded(page, 'scipp HDF5') == sorted(keys)


def test_the_files_menu_downloads_the_results_of_the_rows_selected(
    exporting: Any,
) -> None:
    page = exporting
    first = page.locator('#rows .tabulator-row').first
    key = first.locator('.tabulator-cell[tabulator-field=name]').inner_text()
    first.locator('input').click()

    assert downloaded(page, 'scipp HDF5') == [key]


def test_the_focus_on_a_download_stays_while_a_state_changes_its_count(
    page: Any, batch: Batch, client: Client
) -> None:
    client.wait(batch.reduce(['1']))
    page.click('#files .menu-button')
    button = '#results-downloads button'
    page.wait_for_selector(f'{button}:not([disabled]) small:text-is("1 all")')
    page.focus(button)

    client.wait(batch.reduce(['2']))

    page.wait_for_selector(f'{button} small:text-is("2 all")')
    assert page.is_visible('#files .menu-items')
    assert page.evaluate(f'document.activeElement.matches("{button}")')


def test_the_files_menu_of_an_export_batch_offers_no_download_of_results(
    exporting: Any,
) -> None:
    page = exporting
    exported_by_menu(page, 'files')
    page.click('#files .menu-button')

    assert page.is_hidden('#results-heading')
    assert page.locator('#results-downloads button').count() == 0


def test_a_files_export_offers_no_clear_and_its_removal_says_the_files_go(
    exporting: Any, tmp_path: Path
) -> None:
    page = exporting
    go_to(page, 'I(Q)')
    page.wait_for_selector('#reduce:not([disabled])')
    page.click('#reduce')
    page.wait_for_selector('#reduce .label:has-text("Nothing left to reduce")')
    exported_by_menu(page, 'files')
    label = page_label(page)
    asked: list[str] = []
    page.on('dialog', lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.click('[data-tab=batch]')
    offered = page.is_visible('#clear-batch'), page.is_visible('#remove-clear')
    hint = page.inner_text('#remove-hint')

    page.click('#remove-batch')

    folder = exports_root(tmp_path) / label
    shows(page, 'I(Q)')
    page.wait_for_selector(f'#toast:has-text("in {folder}.")')
    assert offered == (False, False)
    assert hint == 'The files it exported are deleted.'
    assert 'The files it exported are deleted.' in asked[0]
    assert not folder.exists()


def test_export_offers_scicat_once_a_batch_has_no_export_to_it(
    exporting: Any,
) -> None:
    page = exporting
    first = export_methods(page)
    page.click('#network-panel [data-export=catalogue]')
    shows(page, 'SciCat export')

    go_to(page, 'Runs')
    then = export_methods(page)

    assert first == ['Files on the server', 'SciCat']
    assert then == ['Files on the server']


def test_without_a_catalogue_export_offers_files_only(
    browser: Any, tmp_path: Path
) -> None:
    with exporting_demo(browser, tmp_path, None) as page:
        offered = export_methods(page)

    assert offered == ['Files on the server']


def exports_of_iofq(page: Any, methods: Sequence[str]) -> None:
    """Show I(Q), with an export batch of it by each of ``methods``."""
    for method in methods:
        page.pages.export(label_of(page.pages, 'I(Q)'), method)
    to_batch(page, 'I(Q)')


def second_iofq(page: Any) -> None:
    """Make a second batch of I(Q) of "Runs", titled "I(Q) 2"."""
    page.pages.create(
        NewBatch(
            title='I(Q) 2',
            source='measured-runs',
            spec='demo-iofq',
            upstream={'runs': label_of(page.pages, 'Runs')},
        )
    )


def test_the_list_places_an_export_batch_first_under_its_batch_read(
    exporting: Any,
) -> None:
    page = exporting
    second_iofq(page)
    exports_of_iofq(page, ['files'])
    page.click('[data-view=batches]')
    page.wait_for_selector('#batches tr.item:has-text("Files export")')

    listed = page.eval_on_selector_all('#batches tr.item', LISTED)

    assert listed == [
        ['Runs', '8px'],
        ['I(Q)', '28px'],
        ['I(Q): Files export', '48px'],
        ['Subtracted', '48px'],
        ['I(Q) 2', '28px'],
    ]


def test_an_export_to_scicat_without_an_owner_opens_at_its_settings(
    browser: Any, tmp_path: Path
) -> None:
    unknown = functools.cache(lambda _: demo.fake_catalogue('another'))
    with exporting_demo(browser, tmp_path, unknown) as page:
        export_by_menu(page, 'catalogue')
        shows(page, 'SciCat export')
        page.wait_for_selector('[data-tab=settings][aria-selected=true]')
        marked = page.inner_text('#draft .settings-bar-state')

    assert 'Owner' in marked


# The launch page


CATALOGUED = WorkspaceHeader(Header('Commissioning', 'Day 1'), 'p1', 'scicat:fake')


@pytest.fixture
def launch(browser: Any, launcher: Launcher, gate: Gate) -> Iterator[Any]:
    """The launch page, loaded; it fails on an error in the browser's console."""
    with serve(create_launch_app(launcher)) as root:
        page = watched(browser)
        page.root = root
        try:
            yield page
        finally:
            gate.open()
            page.close()
    assert page.errors == []


def test_the_launch_page_lists_the_workspaces_of_the_root(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    create_workspace(launcher.root, 'test', WorkspaceHeader(Header('Test')))

    launch.goto(launch.root)
    launch.wait_for_selector('#workspaces tr.item')

    rows = launch.locator('#workspaces tr.item')
    assert rows.locator('a').all_inner_texts() == ['Commissioning', 'Test']
    assert rows.locator('td:nth-child(3)').all_inner_texts() == [
        'SciCat fake',
        'files.csv of the folder',
    ]
    assert launch.inner_text('#workspaces .description') == 'Day 1'


def test_the_open_form_of_a_new_workspace_leaves_no_empty_toolbar(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'test', WorkspaceHeader(Header('Test')))
    launch.goto(launch.root)
    launch.wait_for_selector('#workspaces tr.item')
    assert launch.is_visible('.toolbar')

    launch.click('#new-workspace-open')

    assert launch.is_visible('#new-workspace')
    assert not launch.is_visible('.toolbar')


def test_a_workspace_made_on_the_launch_page_opens_at_its_batch_page(
    launch: Any, launcher: Launcher
) -> None:
    launch.goto(launch.root)
    launch.fill('#new-name', 'test')
    launch.fill('#new-title', 'Test')
    launch.fill('#new-proposal', 'local')
    launch.select_option('#new-files', 'local')

    launch.click('#new-workspace button[type=submit]')
    launch.wait_for_url(f'{launch.root}workspaces/test/batches/*/')

    # The page fills the title after the URL changes, once its state arrives.
    launch.wait_for_function("document.getElementById('batch-title').value === 'Pairs'")
    assert workspaces(launcher.root) == ['test']


def test_a_click_on_a_workspace_opens_its_batch_page(
    launch: Any, launcher: Launcher, sample: Measure
) -> None:
    sample(1, 'water')
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(launch.root)

    launch.click('#workspaces a:text-is("Commissioning")')

    launch.wait_for_url(f'{launch.root}workspaces/commissioning/batches/*/')
    launch.wait_for_selector('#rows .tabulator-row:has-text("water")')


def test_a_workspace_is_removed_after_a_confirmation_that_says_what_goes(
    launch: Any, launcher: Launcher
) -> None:
    folder = create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(launch.root)
    asked: list[str] = []

    def answer(dialog: Any) -> None:
        asked.append(dialog.message)
        dialog.accept() if len(asked) > 1 else dialog.dismiss()

    launch.on('dialog', answer)
    launch.click('#workspaces tr:has-text("Commissioning") button.remove')
    launch.evaluate('0')  # once the page runs again, the dismissal sent nothing
    kept = (launch.locator('#workspaces tr.item').count(), folder.exists())
    launch.click('#workspaces tr:has-text("Commissioning") button.remove')
    launch.wait_for_selector('#workspaces td.hint:text-is("No workspace yet.")')

    assert kept == (1, True)
    assert not folder.exists()
    assert 'the batches, the history and the stored outputs' in asked[0]


def test_the_outputs_of_a_workspace_are_cleared_after_a_confirmation(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(launch.root)
    asked: list[str] = []

    def answer(dialog: Any) -> None:
        asked.append(dialog.message)
        dialog.accept()

    launch.on('dialog', answer)
    row = launch.locator('#workspaces tr:has-text("Commissioning")')
    row.locator('button.clear').click()
    launch.wait_for_selector('#toast:has-text("Cleared the outputs of Commissioning.")')

    assert 'The batches, their settings and the history stay' in asked[0]
    assert row.locator('button').all_inner_texts() == ['Clear outputs', 'Remove']


def test_the_batch_page_of_a_workspace_links_back_to_the_launch_page(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(f'{launch.root}workspaces/commissioning/')
    launch.wait_for_url(f'{launch.root}workspaces/commissioning/batches/*/')

    launch.click('#home')

    launch.wait_for_url(launch.root)
    launch.wait_for_selector('#workspaces tr.item')


def test_the_link_back_to_the_launch_page_stays_on_one_line_in_a_narrow_window(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.set_viewport_size({'width': 600, 'height': 700})
    launch.goto(f'{launch.root}workspaces/commissioning/')
    launch.wait_for_selector('#home:not([hidden])')

    home = launch.locator('#home')
    size = home.evaluate('a => parseFloat(getComputedStyle(a).fontSize)')

    assert home.bounding_box()['height'] < 2 * size


def test_the_form_hides_the_file_source_if_one_is_allowed(
    browser: Any, tmp_path: Path
) -> None:
    app = App(title='Empty', bindings=[])
    one = Launcher(tmp_path, app, allowed=file_sources(['local']))
    with serve(create_launch_app(one)) as root:
        page = watched(browser)
        page.goto(root)
        page.wait_for_selector('#new-workspace:not([hidden])')  # no workspace yet

        assert page.locator('#new-files-field').is_hidden()
        page.close()
    assert page.errors == []
