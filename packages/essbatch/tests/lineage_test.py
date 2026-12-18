# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row lineage: the rows that a row links to, and the values of the columns that
a batch shows from them.
"""

from typing import Any

import pytest
from ess.batch import BatchManager, Intake, Linked, RowSource
from ess.batch.lineage import RowLink, homes, linked_values, row_links
from pydantic import BaseModel

from ess.apps import Client
from ess.apps.testing import CountingClient

from . import toys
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
    made(intake, PLAIN.name, 'paired', 'pairs')
    return intake


def made(intake: Intake, spec: str, source: str, label: str, **upstream: str) -> None:
    """Make the batch ``label`` of ``source``, which reads ``runs`` as ``runs``."""
    intake.create(
        spec,
        title=label,
        source=source,
        label=label,
        upstream={'runs': 'runs', **upstream},
    )


def _file(intake: Intake, key: str) -> str:
    """The file of the row ``key`` of the batch ``runs``."""
    return intake.manager.batch('runs').table().at[key, 'sample']


def judge(intake: Intake, **verdicts: str) -> None:
    """Set the verdict of rows of ``runs``, by ``_`` and key: ``_1='good'``."""
    runs = intake.manager.batch('runs')
    for key, verdict in verdicts.items():
        edit(runs, key.removeprefix('_'), verdict=verdict)


def verdicts(intake: Intake, label: str) -> dict[str, list[tuple[str, Any]]]:
    shown = homes(intake, label)
    return linked_values(intake.manager, label, shown)['verdict'].rows


def links_of(intake: Intake, key: str) -> list[RowLink]:
    """The links of row ``key`` of ``pairs`` through its runs to ``runs``."""
    found = row_links(intake.manager, 'pairs', {'sample', 'transmission'}, {'runs'})
    return [link for link in found if link.key == key]


def test_a_row_links_to_the_rows_of_the_batch_read_that_hold_its_files(
    intake: Intake,
) -> None:
    assert links_of(intake, '1') == [
        RowLink('1', 'sample', 'runs', '1'),
        RowLink('1', 'transmission', 'runs', '1001'),
    ]


def test_a_link_follows_a_cell_that_a_person_edits(intake: Intake) -> None:
    edit(intake.manager.batch('pairs'), '1', transmission=_file(intake, '1002'))

    assert links_of(intake, '1')[1] == RowLink('1', 'transmission', 'runs', '1002')


def test_a_column_shown_holds_the_cell_of_the_row_linked_through_its_parameter(
    intake: Intake,
) -> None:
    judge(intake, _1='good', _1001='bad')

    # Row 1 links to the transmission run 1001 too, whose verdict is not shown.
    shown = linked_values(intake.manager, 'pairs', homes(intake, 'pairs'))

    assert (shown['verdict'].label, shown['verdict'].column) == ('runs', 'verdict')
    assert shown['verdict'].rows == {
        '1': [('1', 'good')],
        '2': [('2', None)],
        '3': [('3', None)],
    }


def test_a_row_of_a_list_of_runs_shows_the_cell_of_each_whatever_its_key(
    intake: Intake,
) -> None:
    judge(intake, _1='good', _3='good')
    made(intake, SERIES.name, 'together', 'together')
    judge(intake, _3='bad')

    assert verdicts(intake, 'together') == {'1+3': [('1', 'good'), ('3', 'bad')]}


def test_a_column_shown_through_a_result_holds_the_cell_of_the_row_of_the_result(
    intake: Intake, client: Client
) -> None:
    client.wait(list(intake.manager.batch('runs').reduce(['1', '2']).values()))
    judge(intake, _1='good')
    made(intake, PLAIN.name, 'shifted', 'shifted', find='runs')

    assert verdicts(intake, 'shifted') == {'1': [('1', 'good')], '2': [('2', None)]}


def test_links_are_read_only_through_the_parameters_shown(
    intake: Intake, client: Client, refusing: toys.Refusing
) -> None:
    record = intake.manager.batch('runs').reduce(['1'])['1']
    client.wait([record])
    edit(intake.manager.batch('pairs'), '1', offset=str(record.ref('offset')))
    counting = CountingClient(client)
    manager = BatchManager(counting, definitions=refusing, staged=toys.STAGED_NAMES)

    shown = linked_values(manager, 'pairs', homes(intake, 'pairs'))

    assert shown['verdict'].rows['1'] == [('1', None)]
    assert counting.reads['records'] == 0


def test_a_row_whose_row_read_was_removed_shows_none(intake: Intake) -> None:
    runs = intake.manager.batch('runs')
    runs.set_table(runs.table().drop(index=['1']))

    assert '1' not in verdicts(intake, 'pairs')


def test_a_batch_whose_source_shows_no_column_shows_none(intake: Intake) -> None:
    assert homes(intake, 'runs') == {}


class _Thick(PairFills):
    thickness: float


@pytest.mark.parametrize(
    ('fills', 'shows', 'message'),
    [
        (PairFills, {'name': Linked('runs', 'verdict', at='sample')}, 'name is a'),
        (PairFills, {'verdict': Linked('files', 'verdict', at='sample')}, 'no batch'),
        (PairFills, {'verdict': Linked('runs', 'verdict', at='run')}, 'no field'),
        (_Thick, {'verdict': Linked('runs', 'verdict', at='thickness')}, 'no file'),
    ],
)
def test_a_source_rejects_a_column_shown_that_it_cannot_show(
    fills: type[BaseModel], shows: dict[str, Linked], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        RowSource(
            paired,
            fills=fills,
            notes=JUDGED['paired'].notes,
            reads={'runs': RunsRead},
            shows=shows,
        )
