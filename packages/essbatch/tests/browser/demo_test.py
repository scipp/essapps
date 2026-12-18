# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The demo's workspace, the tab Batch and the launch page, in Chromium."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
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
from ess.batch.web import Launcher, Pages, create_app, create_launch_app

from ess.apps import Client

from .. import toys
from ..toys import CHAINED, FIND, SOURCES, STAGED, Gate, Measure, Refusing
from .conftest import (
    KEEP,
    KEPT,
    SHOWN,
    cell,
    expand,
    pill,
    reduce_rows,
    rows_view,
    select,
    serve,
    shows,
    to_batch,
    watched,
)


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
    assert offered == ['(empty)', 'sample', 'transmission', 'background']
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
    demo_page.wait_for_selector(unmet)  # with the counts, not with the state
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
    page: Any, pages: Pages, batch: Batch, sample: Measure, client: Client
) -> None:
    page.click('[data-tab=batch]')
    page.fill('#batch-title', 'Typed')

    sample(4, 'r4')
    with pages.lock:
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
    # The root shows its first batch in the Batches view.
    assert page.url.endswith('/batches/other/')
    assert page.is_visible('#view-batches')
    rows_view(page)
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


def test_a_click_on_a_workspace_opens_the_list_with_its_first_batch_shown(
    launch: Any, launcher: Launcher, sample: Measure
) -> None:
    sample(1, 'water')
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(launch.root)

    launch.click('#workspaces a:text-is("Commissioning")')

    launch.wait_for_url(f'{launch.root}workspaces/commissioning/batches/*/')
    launch.wait_for_selector('#batches tr[aria-current=page]:has-text("Pairs")')
    launch.wait_for_selector(f'{SHOWN}:text-is("Pairs")')
    assert '?' not in launch.url
    rows_view(launch)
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


def test_the_header_of_a_workspace_states_its_proposal(
    launch: Any, launcher: Launcher
) -> None:
    create_workspace(launcher.root, 'commissioning', CATALOGUED)
    launch.goto(f'{launch.root}workspaces/commissioning/')

    launch.wait_for_selector('#proposal:not([hidden])')

    assert launch.inner_text('#workspace') == 'Commissioning'
    assert launch.inner_text('#proposal') == 'Proposal p1'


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
