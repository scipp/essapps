# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The columns that the batch page shows from the rows of a batch read."""

from pathlib import Path
from typing import Any

import pytest
from ess.batch import BatchManager, Intake, frames
from ess.batch.web import Pages, create_app
from fastapi.testclient import TestClient

from ess.apps.files import FileRef, Selector
from ess.apps.testing import FakeFiles

from .toys import FIND, JUDGED, PLAIN, SERIES, Measure, edit


class CountingFiles(FakeFiles):
    """Fake files that count the calls of :meth:`list`."""

    def __init__(self, proposal: str, root: Path) -> None:
        super().__init__(proposal, root)
        self.listings = 0

    def list(self, selector: Selector) -> list[FileRef]:
        self.listings += 1
        return super().list(selector)


@pytest.fixture
def fake(tmp_path: Path) -> CountingFiles:
    return CountingFiles('p1', tmp_path)


@pytest.fixture
def pages(manager: BatchManager, sample: Measure) -> Pages:
    """
    The pages of an intake of ``JUDGED`` with the batch Runs (``runs``) of a
    row per run, sample runs 1 and 3 of water and 2 of sds, each with a
    transmission run but 3; Pairs (``pairs``), a row per sample run; and
    Together (``together``) of the runs 1 and 3, judged good.
    """
    sample(1, 'water')
    sample(2, 'sds')
    sample(3, 'water', partner=False)
    intake = Intake(manager, sources=JUDGED)
    runs = intake.create(FIND.name, title='Runs', source='runs', label='runs')
    upstream = {'runs': 'runs'}
    intake.create(
        PLAIN.name, title='Pairs', source='paired', label='pairs', upstream=upstream
    )
    edit(runs, '1', verdict='good')
    edit(runs, '3', verdict='good')
    intake.create(
        SERIES.name,
        title='Together',
        source='together',
        label='together',
        upstream=upstream,
    )
    return Pages(intake)


def opened(pages: Pages, label: str) -> TestClient:
    return TestClient(create_app(pages), base_url=f'http://testserver/batches/{label}/')


def verdicts(pages: Pages, label: str) -> dict[str, dict[str, Any]]:
    """The cell of the column shown ``verdict`` of each row of ``label``."""
    rows = opened(pages, label).get('/api/state').json()['rows']
    return {row['key']: row['shown']['verdict'] for row in rows}


def judge(pages: Pages, key: str, verdict: str | None) -> None:
    """Set the verdict of row ``key`` on the page of Runs."""
    edit = {'keys': [key], 'column': 'verdict', 'value': verdict}
    assert opened(pages, 'runs').post('/api/cells', json=edit).status_code == 200


def test_a_column_shown_has_the_title_and_editor_of_its_note_and_names_its_batch(
    pages: Pages,
) -> None:
    (shown,) = opened(pages, 'pairs').get('/api/state').json()['shown']

    assert shown['name'] == 'verdict'
    assert shown['title'] == 'Verdict'
    assert shown['editor'] == {'type': 'select', 'options': ['good', 'bad']}
    assert (shown['home'], shown['home_title'], shown['home_column']) == (
        'runs',
        'Runs',
        'verdict',
    )


def test_a_column_shown_is_on_the_page_only_and_not_in_the_batch_table(
    pages: Pages,
) -> None:
    pairs = pages.intake.manager.batch('pairs')
    states, _ = pairs.shown()

    assert verdicts(pages, 'pairs')['1']['text'] == 'good'
    assert 'verdict' not in pairs.table()
    assert 'verdict' not in frames.with_results(pairs, states)


def test_a_row_linked_to_one_row_shows_its_value_and_where_an_edit_goes(
    pages: Pages,
) -> None:
    cell = verdicts(pages, 'pairs')['1']

    assert (cell['value'], cell['text'], cell['home']) == ('good', 'good', '1')


def test_a_row_linked_to_rows_of_one_value_shows_it_and_is_not_edited(
    pages: Pages,
) -> None:
    cell = verdicts(pages, 'together')['1+3']

    assert (cell['text'], cell['home']) == ('good', None)


def test_a_row_linked_to_rows_of_several_values_counts_them_and_is_not_edited(
    pages: Pages,
) -> None:
    judge(pages, '3', 'bad')

    cell = verdicts(pages, 'together')['1+3']

    assert (cell['text'], cell['full_text'], cell['home']) == (
        'good (1), bad (1)',
        '1: good\n3: bad',
        None,
    )


def test_a_row_linked_to_no_row_shows_an_empty_cell_that_is_not_edited(
    pages: Pages,
) -> None:
    runs = pages.intake.manager.batch('runs')
    runs.set_table(runs.table().drop(index=['1']))

    cell = verdicts(pages, 'pairs')['1']

    assert (cell['text'], cell['home']) == ('', None)


def test_an_edit_at_the_home_of_a_cell_shown_reaches_the_batch_and_its_readers(
    pages: Pages,
) -> None:
    page = opened(pages, 'pairs')
    before = page.get('/api/state').json()
    (column,) = before['shown']
    (row,) = [r for r in before['rows'] if r['key'] == '2']
    edited = {
        'keys': [row['shown']['verdict']['home']],
        'column': column['home_column'],
    }

    home = opened(pages, column['home'])
    assert home.post('/api/cells', json=edited | {'value': 'good'}).status_code == 200
    after = {'after': before['revision'], 'start': before['start']}
    polled = page.get('/api/state', params=after).json()

    assert [r['shown']['verdict']['text'] for r in polled['rows']] == ['good'] * 3
    assert list(pages.intake.rows_of('together', {'runs': 'runs'}).index) == [
        '1+3',
        '2',
    ]


def test_a_column_shown_of_a_note_without_an_editor_is_not_edited(
    pages: Pages,
) -> None:
    runs = pages.intake.manager.batch('runs')
    edit(runs, '1', partner=runs.table().at['1001', 'sample'])
    pages.intake.create(
        PLAIN.name,
        title='Tagged',
        source='tagged',
        label='tagged',
        upstream={'runs': 'runs'},
    )

    state = opened(pages, 'tagged').get('/api/state').json()
    (row,) = [r for r in state['rows'] if r['key'] == '1']

    assert state['shown'][0]['editor'] is None
    assert row['shown']['partner']['text'] == runs.table().at['1001', 'sample']
    assert row['shown']['partner']['home'] is None


def test_a_home_without_the_column_shows_empty_cells_that_are_not_edited(
    pages: Pages,
) -> None:
    runs = pages.intake.manager.batch('runs')
    runs.set_table(runs.table().drop(columns=['verdict']))

    state = opened(pages, 'pairs').get('/api/state').json()

    assert (state['shown'][0]['title'], state['shown'][0]['editor']) == (
        'verdict',
        None,
    )
    assert {r['shown']['verdict']['text'] for r in state['rows']} == {''}
    assert {r['shown']['verdict']['home'] for r in state['rows']} == {None}


def test_a_home_that_was_removed_shows_empty_cells_that_are_not_edited(
    pages: Pages,
) -> None:
    pages.intake.manager.remove('runs')

    state = opened(pages, 'pairs').get('/api/state').json()

    assert [c['name'] for c in state['shown']] == ['verdict']
    assert {r['shown']['verdict']['text'] for r in state['rows']} == {''}
    assert {r['shown']['verdict']['home'] for r in state['rows']} == {None}


def test_an_edit_at_home_refreshes_the_cells_shown_and_lists_no_files(
    pages: Pages, fake: CountingFiles
) -> None:
    page = opened(pages, 'pairs')
    before = page.get('/api/state').json()
    judge(pages, '2', 'bad')
    listings = fake.listings

    after = {'after': before['revision'], 'start': before['start']}
    polled = page.get('/api/state', params=after).json()

    assert polled['revision'] > before['revision']
    assert verdicts(pages, 'pairs')['2']['text'] == 'bad'
    assert fake.listings == listings


def test_the_first_state_of_a_page_that_shows_a_column_lists_files_once(
    pages: Pages, fake: CountingFiles
) -> None:
    listings = fake.listings

    opened(pages, 'pairs').get('/api/state')

    assert fake.listings == listings + 1
