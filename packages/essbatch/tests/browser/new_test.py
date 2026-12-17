# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Making a batch on the batch page, in Chromium."""

from collections.abc import Iterator
from typing import Any

import pandas as pd
import pytest
from ess.batch import Batch, BatchManager, Intake
from ess.batch.web import Pages, create_app

from ess.apps.testing import FakeFiles

from .. import toys
from ..toys import CHAINED, FIND, SOURCES, STAGED, Measure
from .conftest import (
    BINS,
    SHOWN,
    add_rows,
    cell,
    editor,
    expand,
    pill,
    select,
    send,
    serve,
    shows,
    stop,
    watched,
)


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


def test_a_batch_of_a_workflow_of_the_same_parameters_starts_with_the_settings_shown(
    page: Any, batch: Batch, manager: BatchManager, label: str
) -> None:
    batch.settings = {**batch.settings, 'binning': {'bins': 5}}
    page.click('[data-view=batches]')
    page.click('#new-batch-open')
    page.select_option('#new-spec', label='Find')
    find = page.is_visible('#new-settings')

    page.select_option('#new-spec', label='Plain')
    page.fill('#new-title', 'Plain')
    page.click('#new-batch [type=submit]')

    page.wait_for_selector(f'{SHOWN}:has-text("Plain")')
    assert not find
    (made,) = (k for k, h in manager.headers().items() if h.title == 'Plain')
    assert manager.batch(made).settings['binning'] == {'bins': 5}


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
