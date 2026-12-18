# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Follow and the list of batches on the batch page, in Chromium."""

from collections.abc import Iterator
from typing import Any

import pytest
from ess.batch import Batch, Intake
from ess.batch.web import Pages, create_app

from ess.apps import Client

from .. import toys
from ..toys import STAGED, Measure
from .conftest import (
    PILLS,
    add_rows,
    cell,
    chain_page,
    gaps,
    pill,
    pills,
    reduce_rows,
    rows_view,
    select,
    serve,
    stop,
    watched,
)


@pytest.fixture
def following(browser: Any, pages: Pages, intake: Intake) -> Iterator[Any]:
    """The page of the batch ``scan`` with no rows yet, made to follow."""
    toys.from_pairs(intake, STAGED.name, title='Scan', label='scan', follow=True)
    with serve(create_app(pages)) as url:
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(f'{url}batches/scan/')
        page.wait_for_selector('#stop-follow:not([hidden])')
        yield page
        page.close()
    assert errors == []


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

    # The tab takes the status from the state and the rest from api/row, so
    # one can arrive before the other.
    page.wait_for_selector('#tab-row .row-head .pill:text-is("settings changed")')
    page.wait_for_selector('#tab-row .differs')
    assert page.inner_text('#tab-row .differs').endswith(' in Binning.')


def test_the_rows_are_counted_every_two_seconds_in_each_view(
    page: Any, pages: Pages, batch: Batch, client: Client
) -> None:
    with pages.lock:
        batch.set_table(batch.table().drop(index=['3']))
    page.click('[data-view=batches]')
    page.wait_for_selector('#batches .pill.st-ready:text-is("2 ready")')

    client.wait(batch.reduce(['1']))

    page.wait_for_selector('#batches .pill.st-done:text-is("1 done")')
    rows_view(page)
    assert all(gap >= 2 for gap in gaps(page, '/api/batches/counts', 2))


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

    with page.expect_console_message(lambda said: said.text == 'Cannot count.'):
        pass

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
