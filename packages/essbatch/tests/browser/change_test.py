# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A change of batch on the batch page: what stays and what goes."""

from pathlib import Path
from typing import Any

import pytest
from ess.batch import Batch, BatchManager, Intake
from ess.batch.web import Pages, create_app

from ess.apps import Client

from .. import toys
from ..toys import STAGED, Gate, Measure
from .conftest import (
    BINS,
    KEEP,
    KEPT,
    PILLS,
    SHOWN,
    add_rows,
    cell,
    chain_page,
    editor,
    gaps,
    held,
    hold,
    make_second,
    reduce_rows,
    release,
    rows_view,
    select,
    serve,
    shows,
    to_batch,
    watched,
)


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


def test_the_browser_tab_and_the_header_name_the_workspace(
    browser: Any, chain_pages: Pages
) -> None:
    named = Pages(
        chain_pages.intake, interval=0.2, title='Toy', workspace='Beamtime 42'
    )

    with chain_page(browser, named, 'again') as page:
        assert page.inner_text('#workspace') == 'Beamtime 42'
        assert page.title() == 'Beamtime 42 · Toy'


def test_the_page_without_a_batch_names_the_workspace(
    browser: Any, intake: Intake
) -> None:
    named = Pages(intake, interval=0.2, title='Toy', workspace='Beamtime 42')

    with serve(create_app(named)) as url:
        page = watched(browser)
        page.goto(url)
        page.wait_for_selector('#new-batch:not([hidden])')

        assert page.inner_text('#workspace') == 'Beamtime 42'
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


def test_the_header_names_the_workspace_then_the_batch_shown_with_its_rows(
    demo_page: Any,
) -> None:
    demo_page.click('#batches a:text-is("I(Q)")')

    demo_page.wait_for_selector(f'{SHOWN}:text-is("I(Q)")')
    assert demo_page.inner_text('#workspace') == 'Demo'
    assert demo_page.inner_text('#network .shown .n') == '3'


def test_the_workspace_in_the_header_leads_to_the_list_that_counts_its_batches(
    demo_page: Any,
) -> None:
    lines = ['#see-batches', '#n-batches']
    on_list = [demo_page.is_visible(s) for s in lines]
    demo_page.click('#batches a:text-is("I(Q)")')
    demo_page.wait_for_selector(f'{SHOWN}:text-is("I(Q)")')
    on_rows = [demo_page.is_visible(s) for s in lines]

    demo_page.click('[data-view=batches]')

    demo_page.wait_for_selector('#view-batches:not([hidden])')
    assert (on_list, on_rows) == ([False, True], [True, False])
    assert demo_page.inner_text('#see-batches') == 'See all 3 batches'
    assert demo_page.inner_text('#n-batches') == '3 batches'
    # The demo's workspace is local: it has no proposal.
    assert not demo_page.is_visible('#proposal')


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
    page: Any,
    pages: Pages,
    batch: Batch,
    sample: Measure,
    client: Client,
    manager: BatchManager,
) -> None:
    page.click('[data-view=batches]')
    listed = page.locator('#batches tr[aria-current=page]')
    listed.locator('.pill:text-is("3 ready")').wait_for()

    manager.change('scan', title='Morning', description='Changed')
    sample(4, 'r4')
    with pages.lock:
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
    hold(page, 'api/batch')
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
    hold(page, 'api/table')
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

    # With two polls, a state would be requested less than a second after another.
    assert all(gap >= 1 for gap in gaps(page, '/api/state', 3))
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
