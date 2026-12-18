# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Row lineage: the rows that a row was made from, and the rows made from it."""

import pandas as pd
import pytest
from ess.batch import BatchManager, Intake, RowSource
from ess.batch.lineage import RowLink, made_from, made_into
from ess.batch.table import KEY
from pydantic import BaseModel

from ess.apps import Client
from ess.spec import RunFile

from .toys import FIND, FROM_RUNS, PLAIN, SERIES, Measure, RunsRead, edit


class _Together(BaseModel):
    runs: list[RunFile]


def _together(runs: pd.DataFrame) -> pd.DataFrame:
    """One row of every sample run, keyed by their keys joined by ``+``."""
    samples = runs[runs['role'].fillna('') == 'sample']
    key = '+'.join(samples.index)
    return pd.DataFrame(
        {'runs': [list(samples['sample'])]}, index=pd.Index([key], name=KEY)
    )


SOURCES = {
    **FROM_RUNS,
    'together': RowSource(_together, fills=_Together, reads={'runs': RunsRead}),
}


@pytest.fixture
def intake(manager: BatchManager, sample: Measure) -> Intake:
    """
    An intake with the batch ``runs`` of a row per run: sample runs 1 and 3
    of water, 2 of sds, and the transmission runs 1001 of water and 1002 of
    sds; and the batch ``pairs`` of a row per sample run, which reads it.
    """
    sample(1, 'water')
    sample(2, 'sds')
    sample(3, 'water', partner=False)
    intake = Intake(manager, sources=SOURCES)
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


def _links(links: list[RowLink]) -> list[tuple[str, str, str, str, str]]:
    return [(x.label, x.key, x.at, x.from_label, x.from_key) for x in links]


def test_a_row_is_made_from_the_rows_of_the_batch_read_that_hold_its_files(
    intake: Intake,
) -> None:
    assert _links(made_from(intake, 'pairs', '1')) == [
        ('pairs', '1', 'sample', 'runs', '1'),
        ('pairs', '1', 'transmission', 'runs', '1001'),
    ]


def test_a_row_lists_each_row_made_from_it(intake: Intake) -> None:
    assert _links(made_into(intake, 'runs', '1001')) == [
        ('pairs', '1', 'transmission', 'runs', '1001'),
        ('pairs', '3', 'transmission', 'runs', '1001'),
    ]


def test_a_row_of_a_list_of_runs_links_to_each_run_whatever_its_key(
    intake: Intake,
) -> None:
    intake.create(
        SERIES.name,
        title='Together',
        source='together',
        label='together',
        upstream={'runs': 'runs'},
    )

    assert _links(made_from(intake, 'together', '1+2+3')) == [
        ('together', '1+2+3', 'runs', 'runs', key) for key in ['1', '2', '3']
    ]
    assert ('together', '1+2+3', 'runs', 'runs', '2') in _links(
        made_into(intake, 'runs', '2')
    )


def test_a_link_follows_a_cell_that_a_person_edits(intake: Intake) -> None:
    edit(intake.manager.batch('pairs'), '1', transmission=_file(intake, '1002'))

    assert _links(made_from(intake, 'pairs', '1'))[1] == (
        'pairs',
        '1',
        'transmission',
        'runs',
        '1002',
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
    offset = str(record.ref('offset'))
    manager.create(
        PLAIN.name,
        title='Shifted',
        label='shifted',
        table=pd.DataFrame(
            {
                'sample': [_file(intake, '1'), _file(intake, '3')],
                'transmission': [_file(intake, '1001')] * 2,
                'offset': [offset, offset],
            },
            index=pd.Index(['a', 'b'], name=KEY),
        ),
    )

    # Made without a source, it reads no batch: its files link to no row.
    assert made_from(intake, 'shifted', 'a') == [
        RowLink('shifted', 'a', 'offset', 'find', 'f1', record.id)
    ]
    assert _links(made_into(intake, 'find', 'f1')) == [
        ('shifted', 'a', 'offset', 'find', 'f1'),
        ('shifted', 'b', 'offset', 'find', 'f1'),
    ]


def test_a_link_to_a_row_that_a_person_removed_is_marked_removed(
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
    edit(intake.manager.batch('pairs'), '1', offset=str(record.ref('offset')))
    find.set_table(find.table().drop(index=['f1']))

    (link,) = (x for x in made_from(intake, 'pairs', '1') if x.at == 'offset')

    assert (link.from_label, link.from_key, link.removed) == ('find', 'f1', True)


def test_lineage_of_a_row_that_the_batch_lacks_raises_key_error(
    intake: Intake,
) -> None:
    with pytest.raises(KeyError):
        made_from(intake, 'pairs', 'nope')
    with pytest.raises(KeyError):
        made_into(intake, 'runs', 'nope')
