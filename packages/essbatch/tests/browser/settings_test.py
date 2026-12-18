# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The settings of the batch page, failed requests, and scroll and focus."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from ess.batch import Batch
from ess.batch.web import Pages, create_app
from fastapi import FastAPI

from ess.apps import Client

from .. import toys
from ..toys import Measure
from .conftest import (
    BINS,
    PILLS,
    cell,
    editor,
    held,
    hold,
    pills,
    reduce_rows,
    release,
    rows_view,
    select,
    send,
    serve,
    stop,
    watched,
)

TOP_ROW = """h => {
  const box = h.getBoundingClientRect();
  const at = document.elementFromPoint(box.left + 80, box.top + 1);
  const row = at.closest('.tabulator-row');
  const top = Math.round(row.getBoundingClientRect().top - box.top);
  return `${row.innerText} at ${top}`;
}"""
"""The row at the top of a table, and where its top is, given the table's holder."""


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


def test_the_row_tab_does_not_show_a_row_after_another_becomes_active(
    page: Any,
) -> None:
    page.click('[data-tab=row]')
    hold(page, 'api/row')
    select(page, 'water')
    held(page, 1)
    select(page, 'sds')
    held(page, 2)

    release(page, 0)

    assert 'Select a row' in page.inner_text('#tab-row')
    release(page, 1)
    page.wait_for_selector('#tab-row .row-head h2:text-is("sds")')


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
        rows_view(page)

        page.wait_for_selector('#rows .tabulator-row:has-text("water")')
        page.close()
    assert errors == []


def test_a_plot_of_the_keys_of_ten_thousand_rows_is_answered(
    page: Any, url: str
) -> None:
    keys = [f'run-{n}' for n in range(10_000)]

    answer = page.request.post(f'{url}api/plot', data={'keys': keys})

    assert answer.ok


APPLY_FILL = (
    "getComputedStyle(document.querySelector('#settings-apply')).backgroundColor"
)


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
    # The strip shrinks in a transition if a poll saw the rows reduce.
    settings_changed.wait_for_function(
        "document.querySelector('#reduce .bar').getBoundingClientRect().width === 0"
    )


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
def holder(
    page: Any, pages: Pages, batch: Batch, sample: Measure, client: Client
) -> Any:
    """The holder of the rows of the page, with more rows than it shows."""
    for run in range(4, 60):
        sample(run, f'r{run}')
    with pages.lock:
        batch.set_table(toys.rows(client))
    page.wait_for_selector('#network .shown .n:text-is("59")')
    return page.locator('#rows .tabulator-tableholder')


def test_the_scroll_position_stays_when_a_row_arrives(
    holder: Any,
    page: Any,
    pages: Pages,
    batch: Batch,
    sample: Measure,
    client: Client,
) -> None:
    holder.evaluate('h => { h.scrollTop = h.scrollHeight / 2; }')
    top = holder.evaluate(TOP_ROW)
    height = holder.evaluate('h => h.scrollHeight')

    sample(60, 'r60')
    with pages.lock:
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
