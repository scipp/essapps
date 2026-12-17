# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""What a row source reads of a batch: optional columns, and the statuses read."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import BatchManager, FolderDefinitions, FromBatch, Intake, RowSource
from ess.batch.source import read_of, unreadable
from ess.batch.table import KEY
from pydantic import BaseModel

from ess.apps import Client, Workspace
from ess.apps.testing import FakeFiles, FakeStore
from ess.spec import Referenced, function_binding

from .toys import NAMED_SAMPLES, SAMPLES, SCALE, Offset, scale


class NamedRead(BaseModel):
    offset: Referenced[Offset]
    name: str | None = None


class Fills(BaseModel):
    offset: Referenced[Offset]


def _offsets(scaled: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({'offset': scaled['offset']}, index=scaled.index)


def test_a_field_with_a_default_reads_its_column_where_the_batch_table_has_it() -> None:
    table = pd.DataFrame(
        {'sample': ['run:1'], 'name': ['water']}, index=pd.Index(['1'], name=KEY)
    )

    read = read_of(NamedRead, table, {'offset': 'offset'}, {'1': 'r1'})

    assert read.loc['1', 'name'] == 'water'


class LabelledRead(BaseModel):
    offset: Referenced[Offset]
    label: str = 'unlabelled'
    count: int = 3


def test_a_field_with_a_default_has_it_where_the_batch_table_lacks_its_column() -> None:
    table = pd.DataFrame({'sample': ['run:1']}, index=pd.Index(['1'], name=KEY))

    read = read_of(LabelledRead, table, {'offset': 'offset'}, {'1': 'r1'})

    assert (read.loc['1', 'label'], read.loc['1', 'count']) == ('unlabelled', 3)
    assert read.loc['1', 'offset'] == 'r1.offset'
    assert unreadable(LabelledRead, SCALE, ['sample']) == []


def test_chosen_by_names_a_column_that_is_read() -> None:
    for column in ('gone', 'offset'):
        with pytest.raises(ValueError, match=f"chosen by '{column}', which is no"):
            chosen_by(column)


def test_a_batch_that_only_chooses_rows_gives_no_result() -> None:
    with pytest.raises(ValueError, match='reads the outputs offset'):
        chosen_by('name')


def chosen_by(column: str) -> RowSource:
    """A source that reads a column ``name`` and an output, chosen by ``column``."""
    return RowSource(
        lambda scaled: scaled,
        fills=Fills,
        reads={'scaled': FromBatch(NamedRead, chosen_by=column)},
    )


def test_a_field_without_a_default_needs_its_column() -> None:
    class Required(BaseModel):
        offset: Referenced[Offset]
        name: str | None

    assert unreadable(Required, SCALE, ['sample']) == [
        'it has no column name: add the column to its batch table, or read '
        'another batch'
    ]


@pytest.fixture
def intake(tmp_path: Path) -> Iterator[Intake]:
    files = FakeFiles('p1', tmp_path)
    for run, name in [(1, 'water'), (2, 'sample A')]:
        files.measure(run, float(run), role='sample', sample=name)
    workspace = Workspace(
        proposal='p1',
        files=files,
        bind=[function_binding(SCALE, scale)],
        store=FakeStore(),
    )
    client = Client(workspace, submitter='anna')
    manager = BatchManager(
        client, definitions=FolderDefinitions(tmp_path / 'definitions')
    )
    sources = {
        'samples': SAMPLES,
        'named': NAMED_SAMPLES,
        'done': RowSource(_offsets, fills=Fills, reads={'scaled': NamedRead}),
        'kept': RowSource(
            _offsets,
            fills=Fills,
            reads={'scaled': FromBatch(NamedRead, ('done', 'settings changed'))},
        ),
    }
    yield Intake(manager, sources=sources)
    workspace.close()


def _scaled(intake: Intake, source: str) -> None:
    """The batch ``s`` of both samples, reduced, then with a new factor."""
    batch = intake.create(SCALE.name, title='Scaled', source=source, label='s')
    intake.manager.client.wait(list(batch.reduce(['1', '2']).values()))
    batch.settings = {'factor': 2.0}
    assert {k: s.status for k, s in batch.state().items()} == {
        '1': 'settings changed',
        '2': 'settings changed',
    }


def test_a_source_reads_the_results_of_the_rows_with_status_done_by_default(
    intake: Intake,
) -> None:
    _scaled(intake, 'samples')

    rows = intake.rows_of('done', {'scaled': 's'})

    assert rows['offset'].isna().all()


def test_a_source_reads_the_results_of_the_rows_with_the_statuses_it_states(
    intake: Intake,
) -> None:
    _scaled(intake, 'samples')
    batch = intake.manager.batch('s')
    records = {k: s.record for k, s in batch.state().items()}

    rows = intake.rows_of('kept', {'scaled': 's'})

    assert rows['offset'].to_dict() == {
        k: str(r.ref('offset')) for k, r in records.items() if r is not None
    }


def test_a_source_reads_a_note_with_a_default_from_a_batch_that_has_it(
    intake: Intake,
) -> None:
    named = intake.create(SCALE.name, title='Named', source='named', label='n')
    intake.manager.client.wait(list(named.reduce(['1', '2']).values()))

    class Names(BaseModel):
        offset: Referenced[Offset]
        name: str | None = None

    def names(scaled: pd.DataFrame) -> pd.DataFrame:
        return scaled[['name']].assign(offset=scaled['offset'])

    class Notes(BaseModel):
        name: str | None

    intake.sources = {
        **intake.sources,
        'names': RowSource(names, fills=Fills, notes=Notes, reads={'scaled': Names}),
    }

    rows = intake.rows_of('names', {'scaled': 'n'})

    assert rows['name'].to_dict() == {'1': 'water', '2': 'sample A'}
