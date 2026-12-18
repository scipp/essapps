# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The columns that the batch page shows from the rows of a batch read."""

from typing import Any

import pytest
from ess.batch import BatchManager, Intake
from ess.batch.web import Pages, create_app
from fastapi.testclient import TestClient

from .toys import FIND, JUDGED, PLAIN, SERIES, Measure, edit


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
