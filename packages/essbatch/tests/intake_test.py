# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Rows of a row source brought into batches by an intake, and Follow."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal

import pandas as pd
import pytest
from ess.batch import (
    Batch,
    BatchManager,
    DefinitionWriteError,
    FilesTable,
    FolderDefinitions,
    Intake,
    Range,
    RowSource,
    rows_of,
)
from ess.batch.auto import Step
from ess.batch.definition import (
    HEADER,
    SETTINGS,
    SOURCE,
    Key,
)
from ess.batch.source import (
    can_fill,
    can_read,
    columns_read,
    outputs_read,
    unfit,
    unreadable,
)
from ess.batch.table import read_table, write_table
from pydantic import BaseModel, Field, create_model

from ess.apps import Client
from ess.apps.testing import FakeFiles
from ess.spec import (
    BackgroundRunFile,
    FileRef,
    MaskFile,
    Referenced,
    RunFile,
    SampleRunFile,
    WorkflowSpec,
)

from .toys import (
    FIND,
    OFFSET_BY,
    PAIR_READS,
    PAIRS,
    PLAIN,
    SAMPLES,
    SOURCES,
    FindParams,
    Measure,
    Offset,
    OffsetReads,
    Outputs,
    PairFills,
    PairNotes,
    Refusing,
    RunsRead,
    edit,
    from_pairs,
    pair,
    step_on,
)


def _again(client: Client, definitions: FolderDefinitions) -> Intake:
    """
    The intake of the fixture made again on ``definitions``, with a manager
    made again, as after a restart.
    """
    return Intake(BatchManager(client, definitions=definitions), sources=SOURCES)


@pytest.fixture
def made(intake: Intake, sample: Measure) -> Intake:
    """
    ``intake`` with runs 1 to 4 measured, run 5 without its transmission
    run, and the batch ``a`` of the rows from run 3 on, and a row ``mine``
    added by hand.
    """
    for run, name in enumerate(['water', 'sds', 'dmso', 'd2o'], start=1):
        sample(run, name)
    sample(5, 'oil', partner=False)
    batch = intake.create(
        PLAIN.name,
        title='A',
        source='pairs',
        choose=lambda given: given[given.run >= 3],
        label='a',
    )
    edit(batch, 'mine', sample='run:1')
    return intake


def test_a_batch_made_from_a_source_takes_and_sees_its_complete_rows(
    made: Intake, definitions: FolderDefinitions
) -> None:
    kept = SOURCE.load(definitions, 'a')

    assert list(made.manager.batch('a').table().index) == ['3', '4', 'mine']
    assert made.row_source('a') == 'pairs'
    assert kept.seen_keys == {'1', '2', '3', '4'}  # not 5, which is incomplete


def test_a_batch_made_from_a_source_keeps_its_fills_when_read_again(
    intake: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    from_pairs(intake, 'plain', title='A', label='a')

    again = BatchManager(client, definitions=definitions).batch('a')

    assert again.source_columns == {'sample', 'transmission'}


def test_a_source_json_with_fills_is_refused_when_read(
    intake: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    from_pairs(intake, 'plain', title='A', label='a')
    kept = definitions.load(SOURCE.key('a'), dict)
    definitions.save(SOURCE.key('a'), {**kept, 'fills': ['sample']})

    with pytest.raises(ValueError, match=r'source\.json: fills: Unexpected'):
        _again(client, definitions).row_source('a')


def test_choose_may_give_columns_that_the_source_does_not(
    intake: Intake, sample: Measure
) -> None:
    sample(1, 'water')

    batch = intake.create(
        PLAIN.name,
        title='A',
        source='pairs',
        choose=lambda given: given.assign(thickness=2.0),
    )

    assert batch.table()['thickness'].tolist() == [2.0]


def test_columns_given_are_empty_and_a_column_of_the_table_keeps_its_cells(
    intake: Intake, sample: Measure
) -> None:
    sample(1, 'water')

    batch = intake.create(
        PLAIN.name,
        title='A',
        source='pairs',
        parameter_columns=['sample', 'thickness'],
    )

    frame = batch.table()
    assert frame['sample'].tolist() == ['uuid:run-1']
    assert frame['thickness'].isna().tolist() == [True]


@pytest.fixture
def four(intake: Intake, sample: Measure) -> Intake:
    """``intake`` with runs 1, 2 and 4 measured, and run 3 without its partner."""
    for run, name in [(1, 'water'), (2, 'sds'), (4, 'ethanol')]:
        sample(run, name)
    sample(3, 'oil', partner=False)
    return intake


@pytest.mark.parametrize(
    ('chosen', 'taken'),
    [
        (Range(first='2'), ['2', '4']),
        (Range(last='2'), ['1', '2']),
        (Range('2', '2'), ['2']),
        (Range(later=True), []),
    ],
    ids=['from', 'to', 'one', 'later'],
)
def test_a_range_takes_the_complete_rows_between_its_ends_and_sees_all(
    four: Intake,
    definitions: FolderDefinitions,
    chosen: Range,
    taken: list[str],
) -> None:
    batch = four.create(PLAIN.name, title='A', source='pairs', choose=chosen)

    assert list(batch.table().index) == taken
    seen_keys = SOURCE.load(definitions, batch.label).seen_keys
    assert seen_keys == {'1', '2', '4'}  # not 3, which is incomplete


@pytest.mark.parametrize(
    ('chosen', 'said'),
    [
        (Range(first='3'), '3 is not a complete row'),
        (Range('2', '1'), 'the row 2 comes after the row 1'),
    ],
    ids=['incomplete', 'reversed'],
)
def test_a_range_that_takes_no_row_of_its_ends_is_refused_and_nothing_is_kept(
    four: Intake, definitions: FolderDefinitions, chosen: Range, said: str
) -> None:
    with pytest.raises(ValueError, match=f'^{said}$'):
        four.create(PLAIN.name, title='A', source='pairs', choose=chosen)

    assert (four.manager.headers(), definitions.labels()) == ({}, [])


def test_a_range_of_the_rows_that_arrive_later_has_no_end() -> None:
    with pytest.raises(ValueError, match='arrive later has no first or last'):
        Range(first='1', later=True)


def test_a_batch_of_the_rows_that_arrive_later_that_follows_gets_only_those(
    four: Intake, fake: FakeFiles, sample: Measure
) -> None:
    batch = four.create(
        'plain', title='A', source='pairs', choose=Range(later=True), follow=True
    )
    sample(5, 'dmso')
    fake.measure(1003, 1.0, role='transmission', sample='oil')  # 3 waited

    step_on(four, batch.label)

    assert list(batch.table().index) == ['3', '5']


def test_a_row_that_waits_when_a_batch_is_made_is_added_by_follow_once_complete(
    intake: Intake, fake: FakeFiles, sample: Measure
) -> None:
    sample(1, 'water')
    sample(2, 'oil', partner=False)
    batch = intake.create('plain', title='A', source='pairs', follow=True)
    fake.measure(1002, 1.0, role='transmission', sample='oil')

    step_on(intake, batch.label)

    assert list(batch.table().index) == ['1', '2']


def test_a_batch_made_without_a_source_has_none(intake: Intake) -> None:
    intake.manager.create('plain', title='A', label='a')

    assert intake.row_source('a') is None
    assert intake.upstream('a') == {}


def _not_registered(name: str, registered: str) -> str:
    """The pattern of the refusal of the source ``name``, which is not registered."""
    return rf'^the source {name} is not registered; registered: {registered}$'


def test_a_source_that_is_not_registered_is_refused(
    intake: Intake, definitions: FolderDefinitions
) -> None:
    with pytest.raises(ValueError, match=_not_registered('runs', 'pairs')):
        intake.create('plain', title='Morning', source='runs')
    with pytest.raises(ValueError, match=_not_registered('runs', 'pairs')):
        intake.rows_of('runs')
    assert definitions.labels() == []


def test_a_row_chosen_that_the_source_does_not_give_is_refused_and_nothing_is_kept(
    intake: Intake, definitions: FolderDefinitions, sample: Measure
) -> None:
    sample(1, 'water')

    def choose(given: pd.DataFrame) -> pd.DataFrame:
        return given.rename({'1': '9'})

    with pytest.raises(ValueError, match=r"choose gives rows \['9'\] that the"):
        intake.create('plain', title='A', source='pairs', choose=choose)
    assert intake.manager.headers() == {}
    assert definitions.labels() == []


@pytest.mark.parametrize(
    'call',
    [
        lambda i: i.row_source('b'),
        lambda i: i.available_rows('b'),
        lambda i: i.add_rows('b', []),
        lambda i: i.follow('b'),
    ],
    ids=['source', 'available_rows', 'add_rows', 'follow'],
)
def test_a_label_that_is_no_batch_is_refused(
    intake: Intake, call: Callable[[Intake], Any]
) -> None:
    with pytest.raises(KeyError):
        call(intake)


def test_the_available_rows_are_those_of_the_source_that_the_table_lacks(
    made: Intake,
) -> None:
    batch = made.manager.batch('a')
    batch.set_table(batch.table().drop('4'))

    available = made.available_rows('a')

    assert available['incomplete'].to_dict() == {
        '1': False,
        '2': False,
        '4': False,
        '5': True,
    }
    assert list(available.columns) == [*made.rows_of('pairs').columns, 'incomplete']


def test_an_incomplete_row_of_the_source_is_available_as_incomplete(
    intake: Intake, sample: Measure
) -> None:
    sample(1, 'water')
    intake.create('plain', title='A', source='pairs', label='a')
    sample(2, 'oil', partner=False)

    assert intake.available_rows('a')['incomplete'].to_dict() == {'2': True}


def test_rows_added_are_put_as_the_source_makes_them_and_seen(
    intake: Intake,
    fake: FakeFiles,
    sample: Measure,
    definitions: FolderDefinitions,
) -> None:
    sample(1, 'water')
    batch = intake.create('plain', title='A', source='pairs', label='a', follow=True)
    sample(2, 'oil', partner=False)

    intake.add_rows('a', ['2'])
    taken = batch.table().loc['2']
    batch.set_table(batch.table().drop('2'))
    fake.measure(1002, 1.0, role='transmission', sample='oil')
    step_on(intake, 'a')

    assert taken['sample'] == 'uuid:run-2'
    assert pd.isna(taken['transmission'])
    assert list(batch.table().index) == ['1']
    assert SOURCE.load(definitions, 'a').seen_keys == {'1', '2'}


def test_a_row_that_a_person_removed_is_added_again(made: Intake) -> None:
    batch = made.manager.batch('a')
    batch.set_table(batch.table().drop('4'))

    made.add_rows('a', ['4'])

    assert list(batch.table().index) == ['3', 'mine', '4']


class NotedNotes(PairNotes):
    flag: bool
    tags: list[str]


def _noted(files: pd.DataFrame) -> pd.DataFrame:
    rows = pair(files)
    return rows.assign(flag=True, tags=[['a', 'b'] for _ in rows.index])


NOTED = RowSource(_noted, fills=PairFills, notes=NotedNotes, reads=PAIRS.reads)
"""The pairs with a note of a number, of true or false, and of a list."""


def _through_csv(batch: Batch, path: Path) -> None:
    write_table(batch.table(), path)
    batch.set_table(read_table(path, batch.spec.params))


@pytest.fixture
def filed(manager: BatchManager, sample: Measure, tmp_path: Path) -> Intake:
    """
    An intake with the source ``noted``, runs 1 to 3 measured, and the batch
    ``a`` of rows 2 and 3, written to a CSV file and read back: its notes
    ``run``, ``flag`` and ``tags`` are text, where the source gives a number,
    true or false, and a list.
    """
    intake = Intake(manager, sources={'noted': NOTED})
    for run, name in enumerate(['water', 'sds', 'dmso'], start=1):
        sample(run, name)
    choose = Range(first='2')
    batch = intake.create(
        PLAIN.name, title='A', source='noted', choose=choose, label='a'
    )
    _through_csv(batch, tmp_path / 'a.csv')
    return intake


NOTES = ['run', 'flag', 'tags']


def test_notes_read_from_a_csv_file_as_text_are_no_changed_cells(
    filed: Intake,
) -> None:
    table = filed.manager.batch('a').table()
    assert set(table[NOTES].dtypes.astype(str)) == {'string'}

    assert filed.changed_rows('a').empty


@pytest.mark.parametrize('replace', [True, False])
def test_a_row_put_into_note_columns_of_text_has_the_cells_of_the_source_as_text(
    filed: Intake, replace: bool
) -> None:
    key = '3' if replace else '1'

    filed.add_rows('a', [key], replace=replace)

    table = filed.manager.batch('a').table()
    assert set(table[NOTES].dtypes.astype(str)) == {'string'}
    assert table.loc[key, NOTES].tolist() == [key, 'True', '["a","b"]']
    assert filed.changed_rows('a').empty


def test_rows_added_to_a_batch_read_from_a_csv_file_of_only_a_header_keep_their_dtypes(
    manager: BatchManager, sample: Measure, tmp_path: Path
) -> None:
    intake = Intake(manager, sources={'noted': NOTED})
    later = Range(later=True)
    batch = intake.create(PLAIN.name, title='A', source='noted', choose=later)
    _through_csv(batch, tmp_path / 'a.csv')
    sample(1, 'water')

    intake.add_rows(batch.label, ['1'])

    assert batch.table()[NOTES].dtypes.astype(str).to_dict() == {
        'run': 'Int64',
        'flag': 'boolean',
        'tags': 'object',
    }


@pytest.mark.parametrize('added_by', ['step', 'add_rows'])
def test_a_row_added_after_make_column_takes_the_setting(
    intake: Intake, client: Client, sample: Measure, added_by: str
) -> None:
    sample(1, 'water')
    settings = {'thickness': 2.0}
    batch = intake.create(
        'plain', title='A', source='pairs', label='a', settings=settings, follow=True
    )
    client.wait(batch.reduce(['1']))
    batch.make_column('thickness')
    sample(2, 'oil')

    if added_by == 'step':
        client.wait(list(step_on(intake, 'a').records.values()))
    else:
        intake.add_rows('a', ['2'])
        client.wait(batch.reduce(['2']))

    assert pd.isna(batch.table().loc['2', 'thickness'])
    assert batch.state()['2'].record.request.params['thickness'] == 2.0
    assert batch.state()['1'].status == 'done'


def test_an_incomplete_row_added_or_stepped_stays_incomplete_whatever_the_settings_kept(
    intake: Intake,
    client: Client,
    sample: Measure,
    definitions: FolderDefinitions,
) -> None:
    sample(1, 'water')
    from_pairs(intake, 'plain', title='A', label='a', follow=True)
    sample(2, 'oil', partner=False)
    kept = definitions.load(SETTINGS.key('a'), dict)
    stale = {**kept['params'], 'transmission': 'run:1001'}
    definitions.save(SETTINGS.key('a'), {**kept, 'params': stale})
    again = _again(client, definitions)  # as after a restart

    again.add_rows('a', ['2'])
    done = step_on(again, 'a')
    state = again.manager.batch('a').state()['2']

    assert again.manager.batch('a').state()['1'].status != 'incomplete'
    assert '2' not in done.records
    assert [(e.loc, e.msg) for e in state.problems] == [(('transmission',), 'empty')]


class JudgedNotes(PairNotes):
    verdict: Literal['good', 'bad'] | None = None


JUDGED = replace(PAIRS, notes=JudgedNotes)
"""The pairs with the note ``verdict``, which the row function leaves out."""


@pytest.fixture
def judged(manager: BatchManager, sample: Measure) -> Intake:
    """
    An intake with the source ``judged``, runs 1 and 2 measured, and the batch
    ``a`` of both rows, with the verdict ``good`` on row 1.
    """
    intake = Intake(manager, sources={'judged': JUDGED})
    sample(1, 'water')
    sample(2, 'oil')
    batch = intake.create(PLAIN.name, title='A', source='judged', label='a')
    edit(batch, '1', verdict='good')
    return intake


def test_a_batch_made_from_a_source_has_an_empty_column_for_a_note_left_out(
    manager: BatchManager,
) -> None:
    intake = Intake(manager, sources={'judged': JUDGED})

    batch = intake.create(
        PLAIN.name, title='A', source='judged', choose=Range(later=True)
    )

    assert str(batch.table()['verdict'].dtype) == 'string'


def test_a_row_added_later_has_an_empty_note_left_out(
    judged: Intake, sample: Measure
) -> None:
    sample(3, 'dmso')

    judged.add_rows('a', ['3'])

    assert judged.manager.batch('a').table()['verdict'].tolist() == [
        'good',
        pd.NA,
        pd.NA,
    ]


def test_a_batch_made_from_a_source_has_a_note_left_out_that_choose_drops(
    manager: BatchManager, sample: Measure
) -> None:
    intake = Intake(manager, sources={'judged': JUDGED})
    sample(1, 'water')

    batch = intake.create(
        PLAIN.name,
        title='A',
        source='judged',
        choose=lambda arrived: arrived[['sample', 'transmission']],
    )

    assert batch.table()['verdict'].isna().tolist() == [True]


class CountedNotes(PairNotes):
    count: int | None = None
    flag: bool | None = None


@pytest.mark.parametrize('added_by', ['step', 'add_rows'])
def test_a_row_added_to_empty_notes_left_out_keeps_their_dtypes(
    manager: BatchManager, sample: Measure, added_by: str
) -> None:
    intake = Intake(manager, sources={'counted': replace(PAIRS, notes=CountedNotes)})
    intake.create(
        PLAIN.name,
        title='A',
        source='counted',
        choose=Range(later=True),
        follow=True,
        label='a',
    )
    sample(1, 'water')

    if added_by == 'step':
        step_on(intake, 'a')
    else:
        intake.add_rows('a', ['1'])

    table = intake.manager.batch('a').table()
    assert list(table.index) == ['1']
    assert table[['count', 'flag']].dtypes.astype(str).to_dict() == {
        'count': 'Int64',
        'flag': 'boolean',
    }


def test_a_note_left_out_that_a_person_set_is_no_changed_cell(
    judged: Intake,
) -> None:
    assert judged.changed_rows('a').empty


def test_a_replaced_row_keeps_a_note_left_out_that_a_person_set(
    judged: Intake, fake: FakeFiles
) -> None:
    for run in ('run:1', 'run:1001'):
        fake.correct(fake.resolve(FileRef(file=run)), sample='h2o')

    judged.add_rows('a', ['1'], replace=True)

    table = judged.manager.batch('a').table()
    assert table.loc['1', ['name', 'verdict']].tolist() == ['h2o', 'good']


def test_a_source_that_no_longer_gives_a_column_of_the_fills_kept_is_named(
    intake: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    from_pairs(intake, 'plain', title='A', label='a', follow=True)
    sources = {'pairs': SAMPLES}  # its code now fills sample only
    again = Intake(BatchManager(client, definitions=definitions), sources=sources)
    said = 'the source pairs: it no longer gives the column transmission'

    with pytest.raises(ValueError, match=said):
        again.available_rows('a')
    with pytest.raises(ValueError, match=said):
        step_on(again, 'a')


def test_a_step_whose_source_is_not_registered_is_refused_and_keeps_nothing(
    client: Client, sample: Measure, definitions: FolderDefinitions
) -> None:
    sample(1, 'water')
    sources = dict(SOURCES)
    intake = Intake(BatchManager(client, definitions=definitions), sources=sources)
    batch = intake.create('plain', title='A', source='pairs', label='a', follow=True)
    typed = batch.table().rename(index={'1': 'typed'})
    batch.set_table(pd.concat([batch.table(), typed]))
    del sources['pairs']

    with pytest.raises(ValueError, match=_not_registered('pairs', 'none')):
        step_on(intake, 'a')

    # A key typed by hand is seen only by a step that reads the source.
    assert SOURCE.load(definitions, 'a').seen_keys == {'1'}


@pytest.mark.parametrize(
    ('keys', 'said'),
    [
        (['9'], r"makes no rows \['9'\]"),
        (['3'], r"rows \['3'\] are in the batch already"),
    ],
)
def test_rows_that_cannot_be_added_are_refused_and_nothing_changes(
    made: Intake, keys: list[str], said: str
) -> None:
    before = made.manager.batch('a').table()

    with pytest.raises(ValueError, match=said):
        made.add_rows('a', keys)

    pd.testing.assert_frame_equal(made.manager.batch('a').table(), before)


def test_a_batch_made_without_a_source_offers_and_takes_no_rows_and_cannot_follow(
    intake: Intake,
) -> None:
    intake.manager.create('plain', title='A', label='a')

    with pytest.raises(ValueError, match='a was not made from a row source'):
        intake.available_rows('a')
    with pytest.raises(ValueError, match='a was not made from a row source'):
        intake.add_rows('a', ['1'])
    with pytest.raises(ValueError, match='a was not made from a row source'):
        intake.follow('a')
    assert intake.following == ()


class _SourceRefused(Refusing):
    """:class:`Refusing` that refuses to save ``source.json`` only."""

    def save(self, key: Key, data: Any) -> None:
        if key[-1] == 'source':
            raise DefinitionWriteError(f'{key}: refused')
        super().save(key, data)


def test_a_batch_whose_source_is_refused_is_removed_again(
    client: Client, definitions: FolderDefinitions, sample: Measure
) -> None:
    sample(1, 'water')
    refusing = _SourceRefused(definitions)
    intake = Intake(BatchManager(client, definitions=refusing), sources=SOURCES)

    with pytest.raises(DefinitionWriteError):
        intake.create('plain', title='A', source='pairs', label='a', follow=True)

    assert intake.manager.headers() == {}
    assert definitions.labels() == []
    assert intake.following == ()


class NoFills(BaseModel):
    """The fills of a source that fills no parameter."""


FILES = {'files': FilesTable()}
"""The reads of a source that reads the files table, without metadata."""


def _broken(files: Any) -> pd.DataFrame:
    raise AssertionError('the source is listed')


@pytest.mark.parametrize(
    ('spec', 'title', 'label', 'said'),
    [
        ('iofq', 'A', None, 'no spec iofq'),
        ('plain', ' ', None, 'a title that is not empty'),
        ('plain', 'A', 'a/b', 'use letters'),
    ],
)
def test_a_spec_title_or_label_is_refused_before_the_source_is_looked_up(
    manager: BatchManager, spec: str, title: str, label: str | None, said: str
) -> None:
    broken = RowSource(_broken, fills=NoFills, reads=FILES)
    intake = Intake(manager, sources={'broken': broken})

    for source in ('broken', 'nope'):
        with pytest.raises(ValueError, match=said):
            intake.create(spec, title=title, source=source, label=label)


@pytest.mark.parametrize(
    ('spec', 'lacked'),
    [('find', ['transmission']), ('repeated', ['sample', 'transmission'])],
)
def test_a_spec_that_lacks_a_parameter_the_source_fills_is_refused(
    intake: Intake, definitions: FolderDefinitions, spec: str, lacked: list[str]
) -> None:
    why = '; '.join(f'{c}: {spec} has no parameter of that name' for c in lacked)
    said = f'the source pairs cannot fill a batch of {spec}: {why}'

    with pytest.raises(ValueError, match=f'^{said}$'):
        intake.create(spec, title='A', source='pairs', label='a')

    assert definitions.labels() == []


# Which specs and batches a source can fill


class RoledParams(BaseModel):
    sample: SampleRunFile
    offset: Offset | Referenced[Offset] | None = None
    thickness: Annotated[float, Field(ge=0)] | None = None


ROLED = WorkflowSpec(
    name='roled',
    version=1,
    title='Roled',
    description='A toy whose sample run has a role.',
    params=RoledParams,
    outputs=Outputs,
)


@pytest.mark.parametrize(
    ('column', 'tp', 'fit'),
    [
        ('sample', SampleRunFile, True),
        ('sample', RunFile, True),  # a run without a role fits every role
        ('sample', BackgroundRunFile, False),
        ('sample', MaskFile, False),
        ('sample', Referenced[Offset], False),
        ('offset', Referenced[Offset], True),
        ('offset', Referenced[Outputs], False),
        ('offset', Offset, False),
        ('thickness', float, True),
        ('thickness', int, False),
        ('thickness', Referenced[Offset], False),
        ('nope', RunFile, False),
    ],
)
def test_a_source_fits_a_spec_by_the_name_and_type_of_each_source_column(
    column: str, tp: Any, fit: bool
) -> None:
    source = RowSource(pair, fills=create_model('Fills', **{column: tp}), reads=FILES)

    assert can_fill(source, ROLED) is fit


def test_why_a_source_does_not_fit_names_each_column_and_its_problem() -> None:
    class Fills(BaseModel):
        sample: BackgroundRunFile
        nope: RunFile

    class Notes(BaseModel):
        offset: str

    source = RowSource(pair, fills=Fills, notes=Notes, reads=FILES)

    assert unfit(source, ROLED) == [
        "sample: the parameter of roled accepts File(kind='raw', role='sample'), "
        "not File(kind='raw', role='background')",
        'nope: roled has no parameter of that name',
        'offset: a note with the name of a parameter of roled; rename the note',
    ]


def test_a_row_function_receives_a_column_per_field_of_metadata_and_no_other(
    client: Client, fake: FakeFiles
) -> None:
    run = fake.measure(1, 1.0, role='sample', sample='water')
    received = []

    def recording(files: pd.DataFrame) -> pd.DataFrame:
        received.append(files)
        return pd.DataFrame()

    reads = {'files': FilesTable(metadata=('run', 'can'))}
    rows_of(client, RowSource(recording, fills=NoFills, reads=reads))

    (files,) = received
    assert files.index.name == 'file'
    assert files.to_dict('index') == {str(run): {'run': 1, 'can': None}}


def test_a_row_function_receives_a_frame_per_table_read_under_its_name(
    client: Client, fake: FakeFiles
) -> None:
    run = fake.measure(1, 1.0, role='sample', sample='water')
    received = {}

    def recording(**frames: pd.DataFrame) -> pd.DataFrame:
        received.update(frames)
        return pd.DataFrame()

    reads = {
        'raw': FilesTable(metadata=('run',)),
        'named': FilesTable(metadata=('sample',)),
        'runs': RunsRead,
        'find': OffsetReads,
    }
    runs = pd.DataFrame({'role': ['sample']}, index=['1'])
    find = pd.DataFrame({'offset': ['r1.offset']}, index=['1'])

    rows_of(
        client,
        RowSource(recording, fills=NoFills, reads=reads),
        {'runs': runs, 'find': find},
    )

    assert list(received) == ['raw', 'named', 'runs', 'find']
    assert received['raw'].to_dict('index') == {str(run): {'run': 1}}
    assert received['named'].to_dict('index') == {str(run): {'sample': 'water'}}
    assert received['runs'] is runs
    assert received['find'] is find


@pytest.mark.parametrize(
    ('read', 'said'),
    [
        ({}, '^give what is read of find, which the source reads of a batch$'),
        (
            {'find': pd.DataFrame(), 'files': pd.DataFrame()},
            '^the source reads no batch as files$',
        ),
    ],
    ids=['a batch read is missing', 'a name that is no batch read'],
)
def test_rows_of_refuses_frames_that_are_not_those_of_the_batches_read(
    client: Client, read: dict[str, pd.DataFrame], said: str
) -> None:
    with pytest.raises(ValueError, match=said):
        rows_of(client, OFFSET_BY, read)


def test_a_source_fills_a_plain_value_and_a_row_waits_until_it_has_one(
    intake: Intake, fake: FakeFiles, sample: Measure
) -> None:
    class ThickFills(PairFills):
        thickness: float

    def thick(files: Any) -> pd.DataFrame:
        given = {str(f.run): f.thickness for f in files.itertuples()}
        rows = pair(files)
        return rows.assign(thickness=[given[k] for k in rows.index])

    source = RowSource(
        thick,
        fills=ThickFills,
        notes=PairNotes,
        reads={'files': FilesTable(metadata=(*PAIR_READS, 'thickness'))},
    )
    filling = Intake(intake.manager, sources={'thick': source})
    filling.create('plain', title='A', source='thick', label='a', follow=True)
    fake.measure(1, 1.0, role='sample', sample='water', thickness=2.0)
    fake.measure(1001, 1.0, role='transmission', sample='water')
    sample(2, 'sds')

    done = filling.step()['a']

    assert isinstance(done, Step)
    assert (done.added, done.incomplete) == (('1',), ('2',))
    assert done.records['1'].request.params['thickness'] == 2.0


@pytest.mark.parametrize(
    ('fills', 'notes', 'said'),
    [
        ({'sample': RunFile | None}, {}, r'Fills.sample: a cell may be empty'),
        ({'sample': RunFile}, {'sample': str}, 'a column is a source column'),
        ({}, {'note': Offset | Outputs}, 'Notes: a union of groups'),
        ({}, {'note': str | Referenced[Offset]}, 'Notes: note: takes text'),
    ],
    ids=[
        '| None on a source column',
        'a column in both',
        'a note that a column cannot type',
        'a note of text or an output',
    ],
)
def test_a_source_whose_models_break_a_rule_is_refused_when_made(
    fills: dict[str, Any], notes: dict[str, Any], said: str
) -> None:
    models = {'fills': _model('Fills', fills), 'notes': _model('Notes', notes)}

    with pytest.raises(ValueError, match=said):
        RowSource(pair, **models, reads=FILES)


def _model(name: str, fields: dict[str, Any]) -> type[BaseModel]:
    return create_model(name, **{n: (tp, ...) for n, tp in fields.items()})


@pytest.mark.parametrize(
    ('reads', 'said'),
    [
        ({}, "^reads is empty: state each table that rows receives, such as reads="),
        (
            {'the files': FilesTable()},
            "^reads: 'the files' cannot be a parameter of rows: use a name such as",
        ),
        ({'class': FilesTable()}, "^reads: 'class' cannot be a parameter of rows"),
        ({'runs': _model('Reads', {})}, '^Reads has no field, so it reads nothing$'),
        (
            {'runs': _model('Reads', {'note': Offset | Outputs})},
            r'^Reads\.note: a union of groups',
        ),
        (
            {'runs': _model('Reads', {'note': str | Referenced[Offset]})},
            '^Reads: note: takes text or an output',
        ),
        (
            {'listed': FilesTable()},
            '^rows has the parameters files, and reads states the tables listed: '
            'name each parameter as its table in reads$',
        ),
    ],
    ids=[
        'no table',
        'a name with a space',
        'a keyword',
        'a model without a field',
        'a field that a column cannot type',
        'a field of text or an output',
        'a table that is no parameter of the row function',
    ],
)
def test_a_source_whose_reads_break_a_rule_is_refused_when_made(
    reads: dict[str, Any], said: str
) -> None:
    with pytest.raises(ValueError, match=said):
        RowSource(pair, fills=NoFills, reads=reads)


class TwoOffsets(BaseModel):
    offset: Offset
    again: Offset


def _spec(outputs: type[BaseModel]) -> WorkflowSpec[Any, Any]:
    return WorkflowSpec(
        name='toy',
        version=1,
        title='Toy',
        description='A toy.',
        params=FindParams,
        outputs=outputs,
    )


class ColumnsAndOutput(BaseModel):
    role: str | None
    thickness: float
    offset: Referenced[Offset]
    earlier: Referenced[Offset] | None
    either: Offset | Referenced[Offset]


def test_a_field_typed_as_one_reference_reads_an_output_and_any_other_a_column() -> (
    None
):
    assert columns_read(ColumnsAndOutput) == ('role', 'thickness', 'earlier', 'either')
    assert outputs_read(ColumnsAndOutput, FIND) == {'offset': 'offset'}
    assert columns_read(OffsetReads) == ()
    assert outputs_read(RunsRead, PLAIN) == {}


def test_a_batch_is_read_of_any_spec_with_one_output_that_fits() -> None:
    class Found(BaseModel):
        found: Offset
        total: float

    assert outputs_read(OffsetReads, _spec(Found)) == {'offset': 'found'}
    assert can_read(OffsetReads, FIND, [])
    assert not can_read(OffsetReads, PLAIN, [])


def test_a_batch_of_a_spec_with_no_output_that_fits_cannot_be_read() -> None:
    said = r'^no output of plain fits offset, which accepts Offset$'
    with pytest.raises(ValueError, match=said):
        outputs_read(OffsetReads, PLAIN)


def test_a_whole_output_is_read_and_not_an_element() -> None:
    class Offsets(BaseModel):
        offsets: list[Offset]

    assert not can_read(OffsetReads, _spec(Offsets), [])


def test_a_batch_of_a_spec_with_several_outputs_that_fit_cannot_be_read() -> None:
    spec = _spec(TwoOffsets)

    assert not can_read(OffsetReads, spec, [])
    with pytest.raises(ValueError, match='the outputs offset, again of toy each fit'):
        outputs_read(OffsetReads, spec)


def test_a_batch_is_read_if_its_table_has_each_column_read() -> None:
    assert can_read(RunsRead, PLAIN, ['sample', 'role', 'name', 'thickness'])
    assert not can_read(RunsRead, PLAIN, ['sample', 'name'])


def test_why_a_batch_cannot_be_read_names_each_column_and_output_that_it_lacks() -> (
    None
):
    assert unreadable(ColumnsAndOutput, PLAIN, ['role', 'either']) == [
        'it has no column thickness: add the column to its batch table, or read '
        'another batch',
        'it has no column earlier: add the column to its batch table, or read '
        'another batch',
        'no output of plain fits offset, which accepts Offset',
    ]


# Which batch follows


@pytest.fixture
def two(intake: Intake) -> Intake:
    """
    ``intake`` with two batches of a source: ``a``, which follows, and ``b``,
    made without Follow.
    """
    intake.create('plain', title='A', source='pairs', label='a', follow=True)
    intake.create('plain', title='B', source='pairs', label='b')
    return intake


def _follows(definitions: FolderDefinitions) -> list[str]:
    """The labels whose ``source.json`` says that they follow."""
    return [
        label
        for label in definitions.labels()
        if (made := SOURCE.load(definitions, label)) is not None and made.follows
    ]


def test_a_source_json_that_cannot_be_read_hides_neither_follow_nor_other_batches(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    two.create('plain', title='C', source='pairs', label='c', follow=True)
    definitions.save(SOURCE.key('a'), {'row_source': 'pairs'})
    again = _again(client, definitions)

    assert again.following == ('c',)
    assert again.row_source('b') == 'pairs'
    with pytest.raises(ValueError, match=r'source\.json: seen_keys: '):
        again.row_source('a')


def test_a_batch_whose_source_json_has_a_batch_read_without_a_name_does_not_follow(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    kept = definitions.load(SOURCE.key('a'), dict)
    definitions.save(SOURCE.key('a'), {**kept, 'upstream': 'b'})
    again = _again(client, definitions)

    assert again.following == ()
    with pytest.raises(ValueError, match=r'source\.json: upstream: '):
        again.upstream('a')


def test_a_batch_made_to_follow_follows_next_to_those_that_follow(
    two: Intake, refusing: Refusing, client: Client, definitions: FolderDefinitions
) -> None:
    assert two.following == ('a',)  # b was made without Follow

    two.create('plain', title='C', source='pairs', label='c', follow=True)

    assert refusing.saved[-2:] == [HEADER.key('c'), SOURCE.key('c')]
    assert two.following == ('a', 'c')
    assert _again(client, definitions).following == ('a', 'c')


def test_a_batch_made_to_follow_follows_also_if_following_was_read_while_made(
    two: Intake, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = two.manager.create

    def create_then_read(*args: Any, **kwargs: Any) -> Any:
        made = create(*args, **kwargs)
        assert two.following == ('a',)  # as a step of Follow reads it meanwhile
        return made

    monkeypatch.setattr(two.manager, 'create', create_then_read)

    two.create('plain', title='C', source='pairs', label='c', follow=True)

    assert two.following == ('a', 'c')


def test_a_refused_batch_made_to_follow_is_removed_and_the_others_follow_on(
    two: Intake, refusing: Refusing, client: Client, definitions: FolderDefinitions
) -> None:
    refusing.part = SOURCE.key('c')

    with pytest.raises(DefinitionWriteError):
        two.create('plain', title='C', source='pairs', label='c', follow=True)

    assert (list(two.manager.headers()), two.following) == (['a', 'b'], ('a',))
    assert _follows(definitions) == ['a']


def test_a_batch_that_follows_with_a_last_row_is_refused_and_nothing_changes(
    two: Intake, definitions: FolderDefinitions, sample: Measure
) -> None:
    sample(1, 'water')

    with pytest.raises(ValueError, match='so it has no last row'):
        two.create(
            'plain',
            title='C',
            source='pairs',
            choose=Range(last='1'),
            label='c',
            follow=True,
        )

    assert (list(two.manager.headers()), two.following) == (['a', 'b'], ('a',))
    assert 'c' not in definitions.labels()


def test_two_batches_that_follow_each_step(two: Intake, sample: Measure) -> None:
    two.follow('b')
    sample(1, 'water')

    done = two.step()

    added = [(k, step.added) for k, step in done.items() if isinstance(step, Step)]
    assert added == [('a', ('1',)), ('b', ('1',))]


def test_a_step_that_raises_on_one_batch_leaves_the_others_their_step(
    intake: Intake, sample: Measure
) -> None:
    broken = False

    def listed(files: Any) -> pd.DataFrame:
        if broken:
            raise ValueError('the files cannot be listed')
        return pair(files)

    flaky = Intake(
        intake.manager,
        sources={**SOURCES, 'flaky': replace(PAIRS, rows=listed)},
    )
    flaky.create('plain', title='A', source='flaky', label='a', follow=True)
    flaky.create('plain', title='B', source='pairs', label='b', follow=True)
    sample(1, 'water')
    broken = True

    done = flaky.step()

    assert str(done['a']) == 'the source flaky: the files cannot be listed'
    assert isinstance(done['b'], Step)
    assert done['b'].added == ('1',)


def test_after_a_stop_the_batch_follows_no_more_also_after_a_restart(
    two: Intake, client: Client, definitions: FolderDefinitions, refusing: Refusing
) -> None:
    two.follow('b')

    two.stop('a')

    assert two.following == ('b',)
    assert list(two.step()) == ['b']
    assert _again(client, definitions).following == ('b',)
    saved = list(refusing.saved)
    two.stop('a')  # it does not follow: nothing is done
    assert refusing.saved == saved


def test_a_stopped_batch_gets_no_rows_at_a_step(
    intake: Intake, sample: Measure
) -> None:
    sample(1, 'water')
    batch = intake.create('plain', title='A', source='pairs', label='a', follow=True)
    intake.stop('a')
    sample(2, 'oil')

    assert intake.step() == {}
    assert list(batch.table().index) == ['1']
    assert intake.available_rows('a')['incomplete'].to_dict() == {'2': False}


def test_a_stopped_batch_follows_again_and_its_step_adds_the_rows_complete_since(
    intake: Intake, sample: Measure
) -> None:
    sample(1, 'water')
    sample(2, 'sds')
    batch = intake.create(
        'plain', title='A', source='pairs', choose=Range(first='2'), label='a'
    )
    sample(3, 'oil')

    intake.follow('a')
    step_on(intake, 'a')

    assert intake.following == ('a',)
    assert list(batch.table().index) == ['2', '3']  # 1 was left out at making


def test_a_batch_that_follows_again_adds_the_rows_that_another_took_meanwhile(
    two: Intake, sample: Measure
) -> None:
    sample(1, 'water')
    two.stop('a')
    two.follow('b')
    two.step()

    two.follow('a')
    two.step()

    assert list(two.manager.batch('a').table().index) == ['1']
    assert list(two.manager.batch('b').table().index) == ['1']


def test_a_batch_told_to_follow_follows_next_to_those_that_follow(
    two: Intake, refusing: Refusing, client: Client, definitions: FolderDefinitions
) -> None:
    two.follow('b')

    assert refusing.saved[-1:] == [SOURCE.key('b')]
    assert two.following == ('a', 'b')
    assert _again(client, definitions).following == ('a', 'b')


def test_a_batch_that_follows_already_is_left_as_it_is(
    two: Intake, refusing: Refusing
) -> None:
    saved = list(refusing.saved)

    two.follow('a')

    assert (two.following, refusing.saved) == (('a',), saved)


def test_a_batch_whose_source_is_not_registered_cannot_follow(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    again = Intake(BatchManager(client, definitions=definitions), sources={})

    with pytest.raises(ValueError, match=_not_registered('pairs', 'none')):
        again.follow('b')
    assert again.following == ('a',)


def test_a_batch_refused_to_follow_does_not_follow(
    two: Intake, refusing: Refusing, client: Client, definitions: FolderDefinitions
) -> None:
    refusing.part = SOURCE.key('b')

    with pytest.raises(DefinitionWriteError):
        two.follow('b')

    assert two.following == ('a',)
    assert _again(client, definitions).following == ('a',)


def test_batches_whose_stored_sources_read_each_other_in_a_cycle_are_named(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    for label, read in [('a', 'b'), ('b', 'a')]:
        made = SOURCE.load(definitions, label)
        assert made is not None
        upstream = {'find': read}
        SOURCE.save(definitions, label, replace(made, follows=True, upstream=upstream))

    with pytest.raises(ValueError, match='read each other in a cycle: a -> b -> a'):
        _again(client, definitions).following


def test_a_batch_removed_through_the_manager_follows_no_longer(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    two.manager.remove('a')

    assert two.following == ()
    assert two.step() == {}
    assert _again(client, definitions).following == ()


@pytest.mark.parametrize(
    'remake',
    [
        lambda i: i.manager.create('plain', title='A again', label='a'),
        lambda i: i.create('plain', title='A again', source='pairs', label='a'),
    ],
    ids=['manager', 'intake'],
)
def test_a_label_removed_and_made_again_without_follow_does_not_follow(
    two: Intake,
    client: Client,
    definitions: FolderDefinitions,
    remake: Callable[[Intake], object],
) -> None:
    two.manager.remove('a')
    remake(two)

    assert two.following == ()
    assert _again(client, definitions).following == ()


class _Counting(Refusing):
    """:class:`Refusing` that counts the tables loaded."""

    def __init__(self, definitions: FolderDefinitions) -> None:
        super().__init__(definitions)
        self.loads = 0

    def load[T](self, key: Key, read: Callable[[Any], T]) -> T | None:
        self.loads += 1
        return super().load(key, read)


def test_which_batch_follows_is_read_again_only_after_a_change_of_the_headers(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    counting = _Counting(definitions)
    intake = Intake(BatchManager(client, definitions=counting), sources=SOURCES)
    assert intake.following == ('a',)
    loads = counting.loads

    assert intake.following == ('a',)
    assert counting.loads == loads
    intake.manager.change('b', title='B again')
    assert intake.following == ('a',)
    assert counting.loads > loads


def test_a_kept_label_without_a_header_follows_not(
    two: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    definitions.delete(('labels', 'a', 'header'))

    assert _again(client, definitions).following == ()


def test_a_batch_follows_on_if_the_definitions_refuse_its_stop(
    two: Intake, refusing: Refusing
) -> None:
    refusing.part = SOURCE.key('a')

    with pytest.raises(DefinitionWriteError):
        two.stop('a')

    assert two.following == ('a',)
