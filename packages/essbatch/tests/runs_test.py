# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A batch with a row per run, and batches whose sources read its columns."""

import pandas as pd
import pytest
from ess.batch import Batch, BatchManager, FolderDefinitions, Intake, RowSource
from ess.batch.auto import Step
from ess.batch.table import KEY
from ess.batch.workflow_map import BatchChoice, batch_choices
from pydantic import BaseModel

from ess.apps import Client
from ess.spec import RunFile

from .toys import (
    FIND,
    FROM_RUNS,
    PLAIN,
    Finishing,
    Measure,
    SampleFills,
    edit,
    step_on,
)

READS_RUNS = {'runs': 'runs'}


@pytest.fixture
def measured(manager: BatchManager, sample: Measure) -> Intake:
    """
    An intake of ``FROM_RUNS`` with the sample runs 1 of water and 2 of sds,
    their transmission runs 1001 and 1002, and the batch ``runs`` of a row
    per run, which follows.
    """
    sample(1, 'water')
    sample(2, 'sds')
    intake = Intake(manager, sources=FROM_RUNS)
    intake.create(FIND.name, title='Runs', source='runs', label='runs', follow=True)
    return intake


def _pairs(intake: Intake) -> Batch:
    """The batch ``pairs`` of ``paired``, which reads ``runs`` and follows."""
    return intake.create(
        PLAIN.name,
        title='Pairs',
        source='paired',
        label='pairs',
        upstream=READS_RUNS,
        follow=True,
    )


class _TypedRuns(BaseModel):
    run: float
    role: str | None
    sample: RunFile


def test_a_row_function_receives_every_row_of_a_batch_with_its_cells_typed_as_declared(
    measured: Intake,
) -> None:
    runs = measured.manager.batch('runs')
    edit(runs, '1001', role='background')
    edit(runs, '2', role=pd.NA)
    received = []

    def recording(runs: pd.DataFrame) -> pd.DataFrame:
        received.append(runs)
        return pd.DataFrame()

    source = RowSource(recording, fills=SampleFills, reads={'runs': _TypedRuns})
    Intake(measured.manager, sources={'recording': source}).rows_of(
        'recording', READS_RUNS
    )

    keys = ['1', '1001', '2', '1002']
    pd.testing.assert_frame_equal(
        received[0],
        pd.DataFrame(
            {
                'run': pd.array([1.0, 1001.0, 2.0, 1002.0], dtype='Float64'),
                'role': pd.array(
                    ['sample', 'background', None, 'transmission'], dtype='string'
                ),
                'sample': runs.table()['sample'].to_numpy(),
            },
            index=pd.Index(keys, name=KEY, dtype='string'),
        ).astype({'sample': 'string'}),
    )


def test_a_source_makes_rows_from_the_columns_of_the_batch_that_it_reads(
    measured: Intake,
) -> None:
    runs = measured.manager.batch('runs').table()

    pairs = _pairs(measured).table()

    assert pairs.to_dict('index') == {
        '1': {
            'name': 'water',
            'sample': runs.at['1', 'sample'],
            'transmission': runs.at['1001', 'sample'],
        },
        '2': {
            'name': 'sds',
            'sample': runs.at['2', 'sample'],
            'transmission': runs.at['1002', 'sample'],
        },
    }
    assert measured.upstream('pairs') == READS_RUNS


def test_a_source_reads_two_batches_and_follow_steps_its_batch_after_both(
    measured: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    finishing = Intake(
        BatchManager(Finishing(client), definitions=definitions), sources=FROM_RUNS
    )
    finishing.create(
        FIND.name, title='Find', source='samples', label='find', follow=True
    )
    shifted = finishing.create(
        PLAIN.name,
        title='Shifted',
        source='shifted',
        label='a',
        upstream={'runs': 'runs', 'find': 'find'},
        follow=True,
    )
    assert shifted.table().empty  # no row of find is done

    done = finishing.step()

    assert finishing.following == ('runs', 'find', 'a')  # not by label
    assert isinstance(done['a'], Step)
    assert done['a'].added == ('1', '2')
    find = finishing.manager.batch('find').state()
    runs = finishing.manager.batch('runs').table()
    assert shifted.table()[['transmission', 'offset']].to_dict('index') == {
        key: {
            'transmission': runs.at[partner, 'sample'],
            'offset': f'{find[key].record.id}.offset',
        }
        for key, partner in [('1', '1001'), ('2', '1002')]
    }


def test_each_batch_read_of_a_source_is_offered_the_batches_that_it_can_read(
    measured: Intake,
) -> None:
    measured.create(FIND.name, title='Find', source='samples', label='find')
    _pairs(measured)
    find = BatchChoice(label='find', title='Find')
    runs = BatchChoice(label='runs', title='Runs')

    assert batch_choices(measured.manager, FROM_RUNS) == {
        'runs': {},
        'samples': {},
        'paired': {'runs': [runs]},
        'shifted': {'runs': [runs], 'find': [find, runs]},
    }


def test_a_batch_whose_source_reads_two_batches_is_refused_without_one_of_them(
    measured: Intake,
) -> None:
    said = '^the source shifted reads a batch as find: give its label$'

    with pytest.raises(ValueError, match=said):
        measured.create(
            PLAIN.name, title='Shifted', source='shifted', upstream=READS_RUNS
        )

    assert set(measured.manager.headers()) == {'runs'}


def test_a_cell_edited_in_the_batch_read_reaches_rows_made_later_and_no_row_made(
    measured: Intake, sample: Measure
) -> None:
    pairs = _pairs(measured)
    before = pairs.table()
    edit(measured.manager.batch('runs'), '1001', name='oil')
    sample(3, 'oil', partner=False)

    measured.step()

    after = pairs.table()
    pd.testing.assert_frame_equal(after.loc[['1', '2']], before)
    assert after.at['3', 'transmission'] == before.at['1', 'transmission']


def test_a_row_removed_from_the_batch_read_keeps_its_run_out_of_rows_made_later(
    measured: Intake, sample: Measure
) -> None:
    runs = measured.manager.batch('runs')
    runs.set_table(runs.table().drop('2'))
    pairs = _pairs(measured)
    sample(3, 'oil')

    measured.step()

    assert list(pairs.table().index) == ['1', '3']
    assert '2' not in runs.table().index


def test_a_batch_cannot_be_made_from_a_batch_read_that_lacks_a_column(
    measured: Intake,
) -> None:
    measured.create(FIND.name, title='Find', source='samples', label='find')
    said = (
        '^the source paired cannot read the batch find as runs: it has no column '
        'role: add the column to its batch table, or read another batch; it has '
        'no column name: add the column to its batch table, or read another batch$'
    )

    with pytest.raises(ValueError, match=said):
        measured.create(
            PLAIN.name, title='Pairs', source='paired', upstream={'runs': 'find'}
        )

    assert set(measured.manager.headers()) == {'runs', 'find'}


def test_a_step_names_the_batch_read_and_the_column_that_it_lacks(
    measured: Intake, sample: Measure
) -> None:
    pairs = _pairs(measured)
    runs = measured.manager.batch('runs')
    runs.set_table(runs.table().drop(columns='role'))
    sample(3, 'oil')
    said = (
        '^the source paired cannot read the batch runs as runs: it has no column '
        'role: add the column to its batch table, or read another batch$'
    )

    with pytest.raises(ValueError, match=said):
        step_on(measured, 'pairs')
    with pytest.raises(ValueError, match=said):
        measured.available_rows('pairs')

    assert list(pairs.table().index) == ['1', '2']


def test_a_number_in_a_note_is_read_as_text_and_a_text_of_a_number_as_the_number(
    measured: Intake,
) -> None:
    """A table file gives a note of run numbers as numbers, an edit as text."""

    class Read(BaseModel):
        name: str | None
        role: int | None

    runs = measured.manager.batch('runs')
    keys = list(runs.table().index)
    numbers = pd.array([70001, None, 7, 8][: len(keys)], dtype='Int64')
    texts = pd.array(['3', None, '4', '5'][: len(keys)], dtype='string')
    runs.set_table(runs.table().assign(name=numbers, role=texts))
    received = []

    def rows(runs: pd.DataFrame) -> pd.DataFrame:
        received.append(runs)
        return pd.DataFrame(index=runs.index)

    source = RowSource(rows, fills=SampleFills, reads={'runs': Read})

    Intake(measured.manager, sources={'read': source}).rows_of('read', READS_RUNS)

    (read,) = received
    assert read['name'].tolist()[:2] == ['70001', pd.NA]
    assert str(read['name'].dtype) == 'string'
    assert read['role'].tolist()[:2] == [3, pd.NA]
    assert str(read['role'].dtype) == 'Int64'


def test_a_cell_of_the_batch_read_that_does_not_fit_its_field_is_named(
    measured: Intake,
) -> None:
    class Numbered(BaseModel):
        role: int

    source = RowSource(lambda runs: runs, fills=SampleFills, reads={'runs': Numbered})
    said = "^the batch runs: row '1', column 'role': 'sample' is not a whole number"

    with pytest.raises(ValueError, match=said):
        Intake(measured.manager, sources={'numbered': source}).rows_of(
            'numbered', READS_RUNS
        )
