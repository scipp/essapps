# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Export batches on the batch page, in Chromium."""

import functools
import zipfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from ess.batch import Batch
from ess.batch.export import exports_root
from ess.batch.web import Pages, create_app, demo, pages_of
from ess.batch.web.models import NewBatch

from ess.apps import Client

from .conftest import LISTED, expand, go_to, pill, seen, serve, shows, to_batch, watched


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

    # The numbers are those of the last count, which can be older than the export.
    pill(page, 'Files export').locator(f'.n:text-is("{done}/{done}")').wait_for()
    pill(page, 'SciCat export').locator('.n:text-is("0/0")').wait_for()
    lefts = page.eval_on_selector_all(
        '#network .net-node', 'ns => ns.map((n) => n.offsetLeft)'
    )
    exports = [
        pill(page, title).evaluate('n => n.offsetLeft')
        for title in ['Files export', 'SciCat export']
    ]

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


def test_collapsed_an_export_batch_shows_its_line_past_columns_without_a_pill_there(
    exporting: Any,
) -> None:
    page = exporting
    export_by_menu(page, 'files')
    shows(page, 'Files export')

    # Between Runs and Files export lie the columns of I(Q) and Subtracted,
    # whose pills are in the rows below.
    line = page.locator('#network path.chain')
    bottom = line.evaluate('p => p.getBBox().y + p.getBBox().height')
    height = page.locator('#network').bounding_box()['height']

    assert seen(page) == ['Runs', 'Files export']
    assert line.evaluate('p => getComputedStyle(p).visibility') == 'visible'
    assert bottom < height


def test_collapsed_the_line_that_skips_a_column_passes_under_the_pill_there(
    exporting: Any,
) -> None:
    page = exporting
    go_to(page, 'Subtracted')

    # Subtracted reads Runs and I(Q); I(Q) sits between them in the row.
    lines = page.locator('#network path.chain')
    bottoms = lines.evaluate_all(
        'ps => ps.map((p) => p.getBBox().y + p.getBBox().height)'
    )
    height = page.locator('#network').bounding_box()['height']

    assert seen(page) == ['Runs', 'I(Q)', 'Subtracted', '+ Export']
    assert len(bottoms) == 3
    assert max(bottoms) < height


def test_the_dashed_line_to_export_starts_at_the_batch_shown(exporting: Any) -> None:
    page = exporting
    expand(page)

    start = page.eval_on_selector_all('#network path.dashed', STARTS)

    assert start == [True]


STARTS = """paths => paths.map((path) => {
  const {x, y} = path.getPointAtLength(0);
  const shown = document.querySelector('#network .net-node.shown');
  const right = shown.offsetLeft + shown.offsetWidth;
  const middle = shown.offsetTop + shown.offsetHeight / 2;
  return Math.abs(x - right) < 1 && Math.abs(y - middle) < 1;
})"""
"""Whether each path starts on the right of the pill of the batch shown."""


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
    page.wait_for_selector(f'#plot-title:text-is("Outputs of {said}")')

    labels = page.locator('#plot-values dt').all_inner_texts()
    files = page.locator('#plot-values dd').nth(1).inner_text().split('\n')

    assert labels == ['Folder', 'Files']
    assert '_record.json' in files
    assert page.locator('#legend li').count() == 0  # the title names the row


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


def test_the_network_draws_the_lines_of_the_chain_over_all_others(
    exporting: Any,
) -> None:
    page = exporting
    page.pages.export(label_of(page.pages, 'I(Q)'), 'files')
    go_to(page, 'Subtracted')
    expand(page)

    chain = page.eval_on_selector_all(
        '#network path:not(.casing)',
        "paths => paths.map((p) => p.classList.contains('chain'))",
    )

    # The line of I(Q) to its export crosses the line of Runs to Subtracted.
    assert chain == sorted(chain)
    assert chain.count(True) == 3


def test_the_network_orders_export_batches_by_the_batch_read_from_right_to_left(
    exporting: Any,
) -> None:
    page = exporting
    for title in ['Runs', 'I(Q)']:
        page.pages.export(label_of(page.pages, title), 'files')
    go_to(page, 'Subtracted')
    expand(page)

    details = page.eval_on_selector_all('#network .net-node', LAST_COLUMN)

    # Runs and I(Q) are both in the first row; I(Q) is further right.
    assert details == ['after Subtracted', 'of I(Q)', 'of Runs']


LAST_COLUMN = """nodes => {
  const right = Math.max(...nodes.map((n) => n.offsetLeft));
  return nodes.filter((n) => n.offsetLeft === right)
    .toSorted((a, b) => a.offsetTop - b.offsetTop)
    .map((n) => n.querySelector('.net-detail').textContent);
}"""
"""The second line of each pill of the last column of the network, from the top."""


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
