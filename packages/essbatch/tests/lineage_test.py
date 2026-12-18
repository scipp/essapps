# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row lineage: the rows that a row was made from, and the columns that a batch
shows from them.
"""

from typing import Any

import pandas as pd
import pytest
from ess.batch import BatchManager, Intake, Linked, RowSource
from ess.batch.lineage import RowLink, row_links, shown_columns
from ess.batch.table import KEY

from ess.apps import Client

from .toys import (
    FIND,
    JUDGED,
    PLAIN,
    SERIES,
    Measure,
    PairFills,
    RunsRead,
    edit,
    paired,
)


@pytest.fixture
def intake(manager: BatchManager, sample: Measure) -> Intake:
    """
    An intake of ``JUDGED`` with the batch ``runs`` of a row per run: sample
    runs 1 and 3 of water, 2 of sds, and the transmission runs 1001 of water
    and 1002 of sds; and the batch ``pairs`` of a row per sample run, which
    reads it.
    """
    sample(1, 'water')
    sample(2, 'sds')
    sample(3, 'water', partner=False)
    intake = Intake(manager, sources=JUDGED)
    intake.create(FIND.name, title='Runs', source='runs', label='runs')
    intake.create(
        PLAIN.name,
        title='Pairs',
        source='paired',
        label='pairs',
        upstream={'runs': 'runs'},
    )
    return intake


def _file(intake: Intake, key: str) -> str:
    """The file of the row ``key`` of the batch ``runs``."""
    return intake.manager.batch('runs').table().at[key, 'sample']


def judge(intake: Intake, **verdicts: str) -> None:
    """Set the verdict of rows of ``runs``, by ``_`` and key: ``_1='good'``."""
    runs = intake.manager.batch('runs')
    for key, verdict in verdicts.items():
        edit(runs, key.removeprefix('_'), verdict=verdict)


def verdicts(intake: Intake, label: str) -> dict[str, list[tuple[str, Any]]]:
    return shown_columns(intake, label)['verdict'].rows


def test_a_row_is_made_from_the_rows_of_the_batch_read_that_hold_its_files(
    intake: Intake,
) -> None:
    assert row_links(intake, 'pairs', ['1']) == [
        RowLink('pairs', '1', 'sample', 'runs', '1'),
        RowLink('pairs', '1', 'transmission', 'runs', '1001'),
    ]


def test_a_link_follows_a_cell_that_a_person_edits(intake: Intake) -> None:
    edit(intake.manager.batch('pairs'), '1', transmission=_file(intake, '1002'))

    assert row_links(intake, 'pairs', ['1'])[1] == RowLink(
        'pairs', '1', 'transmission', 'runs', '1002'
    )


def test_a_reference_links_to_the_row_of_its_record_also_without_a_source(
    intake: Intake, client: Client
) -> None:
    manager = intake.manager
    find = manager.create(
        FIND.name,
        title='Find',
        label='find',
        table=pd.DataFrame(
            {'sample': [_file(intake, '1')]}, index=pd.Index(['f1'], name=KEY)
        ),
    )
    record = find.reduce(['f1'])['f1']
    client.wait([record])
    manager.create(
        PLAIN.name,
        title='Shifted',
        label='shifted',
        table=pd.DataFrame(
            {
                'sample': [_file(intake, '1')],
                'transmission': [_file(intake, '1001')],
                'offset': [str(record.ref('offset'))],
            },
            index=pd.Index(['a'], name=KEY),
        ),
    )

    # Made without a source, it reads no batch: its files link to no row.
    assert row_links(intake, 'shifted') == [
        RowLink('shifted', 'a', 'offset', 'find', 'f1')
    ]


def test_lineage_of_a_row_that_the_batch_lacks_raises_key_error(
    intake: Intake,
) -> None:
    with pytest.raises(KeyError):
        row_links(intake, 'pairs', ['nope'])


def test_a_column_shown_holds_the_cell_of_the_row_linked_through_its_parameter(
    intake: Intake,
) -> None:
    judge(intake, _1='good', _1001='bad')

    # Row 1 links to the transmission run 1001 too, whose verdict is not shown.
    shown = shown_columns(intake, 'pairs')['verdict']

    assert (shown.label, shown.column) == ('runs', 'verdict')
    assert shown.rows == {'1': [('1', 'good')], '2': [('2', None)], '3': [('3', None)]}


def test_a_row_of_a_list_of_runs_shows_the_cell_of_each_whatever_its_key(
    intake: Intake,
) -> None:
    judge(intake, _1='good', _3='good')
    intake.create(
        SERIES.name,
        title='Together',
        source='together',
        label='together',
        upstream={'runs': 'runs'},
    )
    judge(intake, _3='bad')

    assert verdicts(intake, 'together') == {'1+3': [('1', 'good'), ('3', 'bad')]}


def test_a_row_whose_row_read_was_removed_shows_none(intake: Intake) -> None:
    runs = intake.manager.batch('runs')
    runs.set_table(runs.table().drop(index=['1']))

    assert '1' not in verdicts(intake, 'pairs')


def test_a_column_shown_is_no_column_of_the_batch_table(intake: Intake) -> None:
    assert 'verdict' not in intake.manager.batch('pairs').table().columns
    assert 'verdict' not in intake.rows_of('paired', {'runs': 'runs'}).columns


def test_a_batch_whose_source_shows_no_column_shows_none(intake: Intake) -> None:
    assert shown_columns(intake, 'runs') == {}


@pytest.mark.parametrize(
    ('shows', 'message'),
    [
        ({'name': Linked('runs', 'verdict', at='sample')}, 'name is a field'),
        ({'verdict': Linked('files', 'verdict', at='sample')}, "'files', which is no"),
        ({'verdict': Linked('runs', 'verdict', at='run')}, "'run', which is no field"),
    ],
)
def test_a_source_rejects_a_column_shown_that_it_cannot_show(
    shows: dict[str, Linked], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        RowSource(
            paired,
            fills=PairFills,
            notes=JUDGED['paired'].notes,
            reads={'runs': RunsRead},
            shows=shows,
        )
