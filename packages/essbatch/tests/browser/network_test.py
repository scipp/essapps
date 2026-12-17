# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The network of the header of the batch page, in Chromium."""

from typing import Any

import pytest
from ess.batch.web import Pages

from .. import toys
from ..toys import FIND, PLAIN, STAGED
from .conftest import (
    LISTED,
    SHOWN,
    again_of,
    chain_page,
    expand,
    go_to,
    pill,
    seen,
    shows,
    to_batch,
)


def test_the_collapsed_header_shows_the_batches_read_the_batch_shown_and_its_readers(
    browser: Any, chain_pages: Pages
) -> None:
    again_of(chain_pages.intake, 'runs', 'other', 'Other')

    with chain_page(browser, chain_pages, 'again') as page:
        titles = seen(page)
        current = page.get_attribute('#network .net-node.shown', 'aria-current')
        tooltip = pill(page, 'Runs').get_attribute('title')
        lines = page.locator('#network path.chain').count()
        hidden = page.get_attribute('#network svg', 'aria-hidden')
        height = page.locator('header.top').bounding_box()['height']

    assert titles == ['Runs', 'Again', 'Shifted']
    assert current == 'page'
    assert tooltip == 'Runs\nWorkflow: Find\nRows from: runs\nProposal: p1'
    assert (lines, hidden) == (3, 'true')
    assert height == 110  # Runs and Again, of one workflow, take two rows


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


def test_every_line_leaves_a_pill_on_its_right_and_enters_a_pill_on_its_left(
    browser: Any, placed_pages: Pages
) -> None:
    with chain_page(browser, placed_pages, 'again') as page:
        expand(page)

        ends = page.eval_on_selector_all('#network path:not(.casing)', ENDS)

    # Again, Other and the batches placed under them are of the workflow of
    # Runs, in its column: their lines turn back to enter on the left.
    assert ends
    assert all(ends)


ENDS = """paths => paths.map((path) => {
  const pills = [...document.querySelectorAll('#network .net-node')];
  const at = (x, y, side) => pills.some((p) =>
    Math.abs(x - p.offsetLeft - side * p.offsetWidth) < 1 &&
    Math.abs(y - p.offsetTop - p.offsetHeight / 2) < 1);
  const start = path.getPointAtLength(0);
  const end = path.getPointAtLength(path.getTotalLength());
  return at(start.x, start.y, 1) && at(end.x, end.y, 0);
})"""
"""Whether each path starts on the right of a pill and ends on the left of one."""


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


def test_a_collapsed_header_of_one_row_is_its_lead_and_the_gap_below_the_row(
    page: Any,
) -> None:
    header = page.locator('header.top').bounding_box()['height']
    lead = page.locator('.lead').bounding_box()['height']

    # A line that a pill in its row would hide runs in the gap below the row.
    assert header == lead + 8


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

    first, second = sorted(set(lefts))
    assert second - first == 214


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


def test_a_batch_read_only_to_choose_rows_has_a_dotted_line_and_is_not_in_the_chain(
    browser: Any, chosen_pages: Pages
) -> None:
    with chain_page(browser, chosen_pages, 'picked') as page:
        chain = seen(page)
        tooltip = pill(page, 'Picked').get_attribute('title')
        expand(page)
        dotted = page.locator('#network path.chosen')
        (ends,) = page.eval_on_selector_all('#network path.chosen', ENDS)
        classes = dotted.get_attribute('class')
        pill(page, 'Again').dblclick()
        page.wait_for_selector(f'{SHOWN}:text-is("Again")')
        chain_of_again = seen(page)

    assert chain == ['Runs', 'Picked']
    assert 'Rows from: picked of Runs, chosen by sample in Again' in tooltip
    assert ends
    assert 'chain' not in classes.split()
    assert chain_of_again == ['Runs', 'Again', 'Shifted']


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
