# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The grid of rows and the plots of the batch page, in Chromium."""

from typing import Any

import pandas as pd
from ess.batch import Batch, BatchManager, Intake
from ess.batch.web import Pages

from ess.apps import Client
from ess.apps.testing import FakeFiles

from .. import toys
from ..toys import PLAIN, STAGED, Gate, Measure
from .conftest import (
    SHOWN,
    add_rows,
    cell,
    editor,
    reduce_rows,
    select,
    to_batch,
    watched,
)

PLOT = "document.querySelector('#plot .figure-plot')"
"""The first plot of the tab Result, in JavaScript."""

VIEW = '#plot-views [aria-selected=true]'
"""The tab of the view of the results shown."""


def choose_view(page: Any, title: str) -> None:
    page.click(f'#plot-views [data-key="{title}"]')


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
    page.click('header.top', position={'x': 4, 'y': 4})  # outside the grid
    cell(page, 'water', 'thickness').click()
    editor(page).press('Escape')
    unchanged = batch.table()

    toys.edit(batch, '3', thickness=7.0)

    page.wait_for_selector('#rows .tabulator-cell:has-text("7.0")')
    pd.testing.assert_frame_equal(unchanged, before)


SELECTED = '#rows .tabulator-selected [tabulator-field=name]'
"""The name of each row selected."""

ACTIVE = '#rows .active-row [tabulator-field=name]'
"""The name of the active row."""


def name_of(page: Any, name: str) -> Any:
    """The cell Name of the row ``name``, which has no editor."""
    return page.locator('#rows .tabulator-row', has_text=name).locator(
        '[tabulator-field=name]'
    )


def cursor_on(page: Any, name: str) -> str:
    name_of(page, name).hover()
    return name_of(page, name).evaluate('(cell) => getComputedStyle(cell).cursor')


def test_with_none_or_one_selected_a_click_selects_that_row_alone_and_active(
    page: Any,
) -> None:
    name_of(page, 'sds').click()

    page.wait_for_selector(f'{ACTIVE}:text-is("sds")')
    assert page.locator(SELECTED).all_inner_texts() == ['sds']
    name_of(page, 'water').click()
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    assert page.locator(SELECTED).all_inner_texts() == ['water']
    assert page.inner_text('#selection') == '1 selected'
    cell(page, 'oil', 'thickness').click()
    editor(page).wait_for()
    assert page.locator(SELECTED).all_inner_texts() == ['water']


def test_with_several_selected_a_click_on_one_of_them_makes_it_active(
    page: Any,
) -> None:
    select(page, 'water')
    select(page, 'sds')
    select(page, 'oil')

    name_of(page, 'water').click()

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    assert page.locator(SELECTED).all_inner_texts() == ['water', 'sds', 'oil']
    assert cursor_on(page, 'sds') == 'pointer'


def test_with_several_selected_a_click_on_another_row_does_nothing(
    page: Any,
) -> None:
    select(page, 'water')
    select(page, 'sds')
    page.wait_for_selector(f'{ACTIVE}:text-is("sds")')
    assert cursor_on(page, 'oil') == 'default'

    name_of(page, 'oil').click()

    page.wait_for_timeout(300)
    assert page.locator(SELECTED).all_inner_texts() == ['water', 'sds']
    assert page.inner_text(ACTIVE) == 'sds'


def test_a_row_selected_by_its_box_becomes_active_and_stays_at_an_edit_and_reload(
    page: Any, batch: Batch
) -> None:
    select(page, 'water')
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    select(page, 'oil')

    page.wait_for_selector(f'{ACTIVE}:text-is("oil")')
    toys.edit(batch, '3', thickness=7.0)
    page.wait_for_selector(
        '#rows .active-row [tabulator-field="cells.thickness.value"]:has-text("7")'
    )
    page.reload()
    page.wait_for_selector(f'{ACTIVE}:text-is("oil")')
    assert page.locator(SELECTED).all_inner_texts() == ['water', 'oil']


def test_unselected_the_active_row_gives_way_to_the_latest_selected_left(
    page: Any,
) -> None:
    select(page, 'oil')
    select(page, 'water')
    select(page, 'sds')
    name_of(page, 'water').click()
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')

    select(page, 'water')

    page.wait_for_selector(f'{ACTIVE}:text-is("sds")')
    select(page, 'sds')
    page.wait_for_selector(f'{ACTIVE}:text-is("oil")')
    select(page, 'oil')
    page.wait_for_selector(ACTIVE, state='detached')


def test_a_removed_active_row_gives_way_to_the_latest_selected_left(
    page: Any, pages: Pages, batch: Batch
) -> None:
    select(page, 'water')
    select(page, 'oil')
    page.wait_for_selector(f'{ACTIVE}:text-is("oil")')

    with pages.lock:
        batch.set_table(batch.table().drop(index=['3']))

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    assert page.inner_text('#selection') == '1 selected'


def test_a_filter_that_hides_the_active_row_gives_way_to_the_latest_selected_left(
    page: Any, url: str, client: Client
) -> None:
    reduce_rows(page, url, client, '1')
    select(page, 'water')
    select(page, 'sds')
    page.wait_for_selector(f'{ACTIVE}:text-is("sds")')

    page.click('.chip.st-done')

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    assert page.inner_text('#selection') == '1 selected'


def test_the_box_in_the_header_selects_all_rows_and_makes_the_top_row_active(
    page: Any,
) -> None:
    page.click('#rows .tabulator-header input[type=checkbox]')

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    assert page.inner_text('#selection') == '3 selected'


def test_the_active_row_is_marked_current(page: Any) -> None:
    select(page, 'water')
    select(page, 'sds')
    page.wait_for_selector(f'{ACTIVE}:text-is("sds")')

    name_of(page, 'water').click()

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    current = page.locator('#rows .tabulator-row[aria-current=true]')
    assert current.locator('[tabulator-field=name]').all_inner_texts() == ['water']


def same_rows_again(intake: Intake) -> None:
    """A batch ``Other`` of all rows of the source, as the batch ``Scan``."""
    intake.create(
        STAGED.name,
        title='Other',
        description='All rows again',
        source='pairs',
        choose=lambda given: given.assign(thickness=5.0),
        label='other',
    )


def test_a_batch_shown_again_selects_only_its_rows_left(
    page: Any, pages: Pages, intake: Intake, manager: BatchManager
) -> None:
    same_rows_again(intake)
    to_batch(page, 'Other')
    select(page, 'water')
    select(page, 'oil')
    page.wait_for_selector(f'{ACTIVE}:text-is("oil")')
    to_batch(page, 'Scan')
    select(page, 'water')
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    other = manager.batch('other')
    with pages.lock:
        other.set_table(other.table().drop(index=['3']))
    page.click('[data-tab=row]')

    to_batch(page, 'Other')

    page.wait_for_selector('#tab-row .row-head h2:text-is("water")')
    assert page.inner_text('#selection') == '1 selected'


FORGET_ACTIVE = """() => {
  for (const key of Object.keys(sessionStorage)) {
    if (!key.endsWith('/other/')) continue;
    const {active, ...rest} = JSON.parse(sessionStorage[key]);
    sessionStorage[key] = JSON.stringify(rest);
  }
}"""
"""Drops the active row from the stored view of the batch ``other``."""


def test_a_batch_shown_again_with_no_active_row_stored_makes_one_active(
    page: Any, intake: Intake
) -> None:
    same_rows_again(intake)
    to_batch(page, 'Other')
    select(page, 'water')
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    to_batch(page, 'Scan')
    select(page, 'water')
    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    page.evaluate(FORGET_ACTIVE)
    page.click('[data-tab=row]')

    to_batch(page, 'Other')

    page.wait_for_selector('#tab-row .row-head h2:text-is("water")')


def test_the_row_tab_shows_the_active_row(page: Any) -> None:
    page.click('[data-tab=row]')
    select(page, 'water')
    select(page, 'sds')
    page.wait_for_selector('#tab-row .row-head h2:text-is("sds")')

    name_of(page, 'water').click()

    page.wait_for_selector('#tab-row .row-head h2:text-is("water")')
    select(page, 'water')
    page.wait_for_selector('#tab-row .row-head h2:text-is("sds")')


ASKED = '#edit-rows[open]'
"""The dialog that asks which rows an edit writes to."""


def edit_oil_with_water_checked(page: Any) -> None:
    """Check water and oil, oil the active row, and set its thickness to 4."""
    for name in ['water', 'oil']:
        select(page, name)
    cell(page, 'oil', 'thickness').click()
    editor(page).fill('4')
    editor(page).press('Enter')
    page.wait_for_selector(ASKED)


def assert_water_and_oil_checked(page: Any) -> None:
    assert page.locator(SELECTED).all_inner_texts() == ['water', 'oil']
    assert page.inner_text(ACTIVE) == 'oil'


def test_an_edit_in_a_row_checked_with_others_asks_which_rows(page: Any) -> None:
    edit_oil_with_water_checked(page)

    dialog = page.locator(ASKED)
    assert dialog.locator('h3').inner_text() == (
        'Set Thickness to 4 on the 2 selected rows?'
    )
    assert dialog.locator('button').all_inner_texts() == [
        'Only on oil',
        'On all 2 rows',
    ]
    assert page.evaluate('document.activeElement.textContent') == 'Only on oil'


def test_an_edit_written_on_all_selected_rows(page: Any, batch: Batch) -> None:
    edit_oil_with_water_checked(page)

    page.click(f'{ASKED} button:text-is("On all 2 rows")')

    page.wait_for_selector('#toast:has-text("Thickness set on 2 rows")')
    thickness = batch.table()['thickness']
    assert (list(thickness[['1', '3']]), pd.isna(thickness['2'])) == ([4.0, 4.0], True)
    assert_water_and_oil_checked(page)


def test_enter_writes_an_edit_on_its_row_only(page: Any, batch: Batch) -> None:
    before = batch.table()['thickness']['1']
    edit_oil_with_water_checked(page)

    page.keyboard.press('Enter')

    cell(page, 'oil', 'thickness').filter(has_text='4').wait_for()
    assert list(batch.table()['thickness'][['1', '3']]) == [before, 4.0]
    assert_water_and_oil_checked(page)


def test_escape_cancels_an_edit_of_several_rows(page: Any, batch: Batch) -> None:
    before = batch.table()
    shown = cell(page, 'oil', 'thickness').inner_text()
    edit_oil_with_water_checked(page)

    page.keyboard.press('Escape')

    page.wait_for_selector(ASKED, state='detached')
    assert cell(page, 'oil', 'thickness').inner_text() == shown
    pd.testing.assert_frame_equal(batch.table(), before)
    assert_water_and_oil_checked(page)


def test_an_edit_of_the_one_row_checked_asks_nothing(page: Any, batch: Batch) -> None:
    select(page, 'oil')
    cell(page, 'oil', 'thickness').click()
    editor(page).fill('4')
    editor(page).press('Enter')

    cell(page, 'oil', 'thickness').filter(has_text='4').wait_for()
    assert batch.table().at['3', 'thickness'] == 4.0
    assert page.locator(ASKED).count() == 0


def test_an_edit_of_a_note_in_a_row_checked_with_others_writes_each(
    page: Any, batch: Batch
) -> None:
    for name in ['water', 'oil']:
        select(page, name)

    cell(page, 'oil', 'run').click()
    editor(page).fill('9')
    editor(page).press('Enter')
    page.click(f'{ASKED} button:text-is("On all 2 rows")')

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
    page: Any, pages: Pages, batch: Batch
) -> None:
    select(page, 'oil')

    with pages.lock:
        batch.set_table(batch.table().drop(index=['3']))

    page.locator('#rows .tabulator-row', has_text='oil').wait_for(state='detached')
    assert page.errors == []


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
    page.click('header.top', position={'x': 4, 'y': 4})  # outside the grid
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
    choose_view(page, 'By label')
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
    # The plot shows a result before the row is done, and the legend then names the row.
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    page.wait_for_selector('#plot .main-svg')

    choose_view(page, 'By label')

    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.locator('#legend .name').all_inner_texts() == ['low', 'high']
    assert page.inner_text('#plot-title') == 'Total of oil'
    page.reload()
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.inner_text(VIEW) == 'By label'


def test_the_legend_and_the_title_add_the_key_to_a_name_that_two_rows_have(
    page: Any, batch: Batch, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('.chip.st-done .n:text-is("3")')

    toys.edit(batch, '2', name='water')

    # The names of the curves are in the answer of api/plot and the names in the
    # legend in the state, so one can arrive before the other.
    page.wait_for_function(f"{PLOT}?.data?.[1]?.name === 'water (2)'")
    page.wait_for_function(
        "[...document.querySelectorAll('#legend .name')].map((n) => n.textContent)"
        ".join() === 'water (1),water (2),oil'"
    )
    choose_view(page, 'By label')
    page.wait_for_selector('#plot-title:text-is("Total of oil")')
    name_of(page, 'water').first.click()
    page.wait_for_selector('#plot-title:text-is("Total of water (1)")')


def test_a_one_row_view_lists_its_row_in_the_legend_only_unless_done(
    page: Any, batch: Batch, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    choose_view(page, 'By label')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    done = page.locator('#legend .name').all_inner_texts()

    toys.edit(batch, '3', thickness=7.0)

    page.wait_for_selector('#legend .pill')
    assert done == ['low', 'high']
    assert page.locator('#legend .name').all_inner_texts() == ['oil', 'low', 'high']


def test_a_one_row_view_shows_the_active_row_and_how_to_show_another(
    page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    choose_view(page, 'By label')
    for name in ['water', 'sds', 'oil']:
        select(page, name)
    page.wait_for_selector('#plot-title:text-is("Total of oil")')
    plots: list[str] = []
    page.on('request', lambda r: plots.append(r.url) if '/api/plot' in r.url else None)

    name_of(page, 'water').click()

    page.wait_for_selector('#plot-title:text-is("Total of water")')
    assert page.inner_text('#plot-note') == (
        'Shows water, one of 3 rows selected. Click a selected row to show it.'
    )
    page.wait_for_timeout(300)
    assert len(plots) == 1


def test_a_curve_view_asks_no_plot_when_another_selected_row_becomes_active(
    page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    choose_view(page, 'Total')
    select(page, 'water')
    select(page, 'sds')
    page.wait_for_function(f'{PLOT}?.data?.length === 2')
    page.wait_for_timeout(300)
    plots: list[str] = []
    page.on('request', lambda r: plots.append(r.url) if '/api/plot' in r.url else None)

    name_of(page, 'water').click()

    page.wait_for_selector(f'{ACTIVE}:text-is("water")')
    page.wait_for_timeout(300)
    assert plots == []


def test_the_choice_of_the_view_keeps_the_focus_and_its_value_while_rows_arrive(
    page: Any, pages: Pages, batch: Batch, sample: Measure, client: Client
) -> None:
    choose_view(page, 'By label')

    sample(4, 'r4')
    with pages.lock:
        batch.set_table(toys.rows(client))

    page.wait_for_selector('#rows .tabulator-row:has-text("r4")')
    assert page.evaluate('document.activeElement.dataset.key') == 'By label'
    assert page.inner_text(VIEW) == 'By label'


def test_the_choice_of_the_view_offers_the_views_of_the_batch_shown(
    page: Any, manager: BatchManager
) -> None:
    manager.create(PLAIN.name, title='Plain', label='plain')
    options = page.locator('#plot-views [role=tab]')
    staged = options.all_inner_texts()

    to_batch(page, 'Plain')

    assert staged == ['Total', 'By label', 'Image', 'Banks']
    assert options.all_inner_texts() == ['Outputs']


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
    choose_view(page, 'By label')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert scales() == [('linear', 'false'), ('linear', 'false')]

    page.click('[data-axis="y"]')

    page.wait_for_function(f"{PLOT}?.layout?.yaxis?.type === 'log'")
    assert scales() == [('linear', 'false'), ('log', 'true')]
    page.reload()
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert scales() == [('linear', 'false'), ('log', 'true')]
    choose_view(page, 'Total')
    page.wait_for_function(f"!['low', undefined].includes({PLOT}?.data?.[0]?.name)")
    assert scales() == [('log', 'true'), ('log', 'true')]


def test_an_image_view_keeps_its_axes_and_hides_the_log_toggles(
    page: Any, client: Client
) -> None:
    page.click('#reduce')
    client.wait(client.records())
    # The plot shows a result before the row is done, and the legend then names the row.
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    page.wait_for_selector('#plot .main-svg')
    page.click('[data-axis="x"]')

    choose_view(page, 'Image')

    page.wait_for_function(f"{PLOT}?.data?.[0]?.type === 'heatmap'")
    assert page.locator('.axes').is_hidden()
    assert page.locator('#legend .name').all_inner_texts() == ['Centre']
    assert page.inner_text('#plot-title') == 'Counts of oil'
    xaxis = page.evaluate(f'{PLOT}.layout.xaxis')
    assert ('exponentformat' in xaxis, xaxis['title']['text']) == (False, 'x [m]')
    assert page.evaluate(f'{PLOT}.layout.yaxis.scaleanchor') == 'x'
    choose_view(page, 'Total')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.type === 'scatter'")
    assert page.locator('.axes').is_visible()
    assert page.evaluate(f'{PLOT}.layout.xaxis.type') == 'linear'


def test_an_images_view_draws_a_titled_plot_per_image_and_a_curve_view_one(
    page: Any, client: Client
) -> None:
    page.set_viewport_size({'width': 1920, 'height': 1080})
    page.click('#reduce')
    client.wait(client.records())
    # The plot shows a result before the row is done, and the legend then names the row.
    page.wait_for_selector('.chip.st-done .n:text-is("3")')
    page.wait_for_selector('#plot .main-svg')

    choose_view(page, 'Banks')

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
    assert page.locator('#legend .name').all_inner_texts() == ['Centre']
    assert page.inner_text('#plot-title') == 'Counts of oil'
    choose_view(page, 'By label')
    page.wait_for_function(f"{PLOT}?.data?.[0]?.name === 'low'")
    assert page.locator('#plot .figure-plot').count() == 1
    assert page.locator('#plot .figure-title').is_hidden()
    page.click('[data-axis="y"]')
    page.wait_for_function(f"{PLOT}?.layout?.yaxis?.type === 'log'")
