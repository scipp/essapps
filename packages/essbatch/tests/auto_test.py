# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Automatic reduction: which rows a step adds and reduces, and why a row did not
run; what a source makes.
"""

from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from ess.batch import (
    Batch,
    BatchManager,
    CorrectedFiles,
    DefinitionWriteError,
    FileInfo,
    FolderDefinitions,
    Intake,
    RowFunction,
    RowSource,
    rows_of,
)
from ess.batch.auto import Step, added, step
from ess.batch.definition import SOURCE
from ess.batch.table import KEY, cell_of
from pydantic import BaseModel

from ess.apps import Client, Record, Workspace
from ess.apps.folder import open_folder
from ess.apps.testing import FakeFiles, StagedFunction
from ess.spec import Binding, FileRef, RunFile, function_binding

from .toys import (
    FIND,
    PAIRS,
    PLAIN,
    REPEATED,
    SAMPLES,
    SOURCES,
    STAGED,
    Flaky,
    Measure,
    OffsetFills,
    PairFills,
    PairNotes,
    Refusing,
    edit,
    from_pairs,
    pair,
    rows,
    step_on,
    unreachable,
)

SETTINGS: dict[str, Any] = {'binning': {'bins': 2}}


class ThickFills(PairFills):
    thickness: float


class RepeatedFills(BaseModel):
    sample_runs: list[RunFile]
    trans_runs: list[RunFile]


class Stepping:
    """
    Steps of one batch on ``source``, each given the keys that the one before
    seen, as the manager keeps them; what the last step refused and
    which rows are incomplete.
    """

    def __init__(
        self, batch: Batch, source: RowSource, seen_keys: Iterable[str] = ()
    ) -> None:
        self.batch, self.source = batch, source
        self.seen_keys = frozenset(seen_keys)
        self.submit_errors: Mapping[str, str] = {}
        self.incomplete: tuple[str, ...] = ()

    def step(self) -> Mapping[str, Record]:
        """A step; the records of the rows it reduced, by key."""
        given = rows_of(self.batch.client, self.source)
        done = step(self.batch, given, self.seen_keys)
        self.seen_keys = done.seen_keys
        self.submit_errors, self.incomplete = done.submit_errors, done.incomplete
        return done.records


@pytest.fixture
def loop(batch: Batch) -> Stepping:
    return Stepping(batch, PAIRS)


def _loop(
    client: Any, make: RowFunction = pair, fills: type[BaseModel] = PairFills
) -> Stepping:
    """A loop on ``client``, which may be a fake that wraps a client."""
    batch = Batch(client, PLAIN, label='scan', table=rows(client))
    return Stepping(batch, RowSource(make, fills=fills, notes=PairNotes))


def _changed(make: RowFunction, **cells: Any) -> RowFunction:
    """``make``, with ``cells`` set in each row that it makes, by key."""

    def changed(files: Sequence[FileInfo]) -> pd.DataFrame:
        frame = make(files)
        for key, row in cells.items():
            for column, cell in row.items():
                if column not in frame.columns:
                    frame[column] = pd.Series(None, index=frame.index, dtype=object)
                if key in frame.index:
                    frame.loc[key, column] = cell
        return frame

    return changed


# What a source makes


def test_a_source_makes_a_table_with_a_column_for_each_it_fills(
    client: Client, sample: Measure
) -> None:
    empty = rows_of(client, SAMPLES)
    sample(1, 'water')

    made = rows_of(client, replace(PAIRS, fills=OffsetFills))

    assert (empty.index.name, list(empty.columns)) == (KEY, ['sample'])
    assert list(made.index) == ['1']
    assert list(made.columns) == ['run', 'name', 'sample', 'transmission', 'offset']
    assert made.loc['1', 'transmission'] == 'uuid:run-1001'
    assert made['offset'].isna().all()


def test_a_source_that_makes_a_key_twice_is_refused(
    client: Client, sample: Measure
) -> None:
    sample(1, 'water')
    twice = replace(PAIRS, rows=lambda files: pd.concat([pair(files)] * 2))

    with pytest.raises(ValueError, match="the key '1' is given twice"):
        rows_of(client, twice)


# Which rows a step adds


def table(**rows: dict[str, Any]) -> pd.DataFrame:
    frame = pd.DataFrame.from_dict(rows, orient='index')
    return frame.rename_axis(KEY)


def test_a_step_adds_the_rows_new_and_complete_with_the_columns_of_the_table() -> None:
    held = table(a={'sample': 's', 'transmission': 't'})
    given = table(
        a={'sample': 's2', 'transmission': 't', 'note': 1},
        b={'sample': 's', 'transmission': 't', 'note': 2},
        c={'sample': 's', 'transmission': None, 'note': 3},
        d={'sample': 's', 'transmission': 't', 'note': 4},
    )

    new, incomplete = added(held, given, ('sample', 'transmission'), {'d'})

    assert new.to_dict('index') == {'b': {'sample': 's', 'transmission': 't'}}
    assert list(incomplete) == ['c']


def test_a_row_waits_until_it_is_complete_and_is_not_in_the_table(
    client: Client, fake: FakeFiles
) -> None:
    loop = _repeated(client)
    fake.measure(1, 1.0, role='sample', sample='1')

    assert loop.step() == {}
    assert loop.incomplete == ('1',)
    assert list(loop.batch.table().index) == []


def _per_sample(files: Sequence[FileInfo]) -> pd.DataFrame:
    """
    A row per sample, with its sample and transmission runs so far, in run
    order; ``trans_runs`` is empty until a transmission run arrives.
    """
    runs: dict[str, dict[str, list[str]]] = {}
    for f in sorted(files, key=lambda f: f.metadata['run']):
        column = 'trans_runs' if f.metadata['role'] == 'transmission' else 'sample_runs'
        runs.setdefault(f.metadata['sample'], {}).setdefault(column, []).append(
            str(f.ref)
        )
    frame = pd.DataFrame.from_dict(runs, orient='index')
    return frame.rename_axis(KEY)


def _repeated(client: Client) -> Stepping:
    source = RowSource(_per_sample, fills=RepeatedFills)
    table = rows_of(client, source)
    batch = Batch(
        client,
        REPEATED,
        label='repeated',
        table=table,
        source_columns=source.source_columns,
    )
    return Stepping(batch, source)


# The files of a sample and its transmission, in
# the order they arrive: name, run, role, and sample.
ARRIVALS = [
    ('s1', 1, 'sample', '1'),
    ('t1', 2, 'transmission', '1'),
    ("s1'", 3, 'sample', '1'),
    ("t1'", 4, 'transmission', '1'),
    ('s2', 5, 'sample', '2'),
    ('t2', 6, 'transmission', '2'),
]


def test_a_row_is_added_once_complete_and_not_changed_when_its_files_change(
    client: Client, fake: FakeFiles
) -> None:
    loop = _repeated(client)
    names: dict[FileRef, str] = {}
    seen = {}
    for name, run, role, sample in ARRIVALS:
        names[fake.measure(run, float(run), role=role, sample=sample)] = name
        records = loop.step()
        client.wait(list(records.values()))
        seen[name] = {
            key: tuple(
                [names[f] for f in r.request.params[column]]
                for column in ('sample_runs', 'trans_runs')
            )
            for key, r in records.items()
        }
        assert loop.submit_errors == {}

    assert {name: rows for name, rows in seen.items() if rows} == {
        't1': {'1': (['s1'], ['t1'])},
        't2': {'2': (['s2'], ['t2'])},
    }
    state = loop.batch.state()
    assert {key: s.status for key, s in state.items()} == {
        '1': 'done',
        '2': 'done',
    }


def test_each_new_row_is_reduced_once(
    loop: Stepping, client: Client, sample: Measure
) -> None:
    sample(1, 'water')
    sample(2, 'sds')
    first = loop.step()
    client.wait(first)
    sample(3, 'water', partner=False)

    assert list(first) == ['1', '2']
    assert list(loop.step()) == ['3']
    assert loop.step() == {}
    assert loop.seen_keys == {'1', '2', '3'}


def test_a_step_adds_no_row_that_is_seen(client: Client, sample: Measure) -> None:
    sample(1, 'water')
    sample(2, 'sds')
    batch = Batch(client, PLAIN, label='scan', table=rows(client).drop('1'))
    loop = Stepping(batch, PAIRS, seen_keys={'1'})

    assert list(loop.step()) == ['2']
    assert list(batch.table().index) == ['2']


@pytest.mark.parametrize(
    ('change', 'text'),
    [
        ('a newer transmission run', 'done'),
        ('a cell set by a person', 'outdated'),
        ('its runs arrive again', 'done'),
        ('its sample named by run', 'done'),
        ('its reduction failed', 'failed'),
    ],
)
def test_a_row_with_a_result_is_left_to_a_person(
    client: Client, sample: Measure, fake: FakeFiles, change: str, text: str
) -> None:
    by_run = _changed(pair, **{'1': {'sample': 'run:1'}})
    loop = _loop(client, by_run if change == 'its sample named by run' else pair)
    run = sample(1, 'water')
    if change == 'its reduction failed':
        fake.corrupt(run)
    client.wait(loop.step())

    if change == 'a newer transmission run':
        fake.measure(1005, 2.0, role='transmission', sample='water')
    elif change == 'a cell set by a person':
        other = fake.measure(77, 7.0, role='sample', sample='other')
        edit(loop.batch, '1', sample=cell_of(other))
    elif change == 'its runs arrive again':
        sample(1, 'water')

    assert loop.step() == {}
    assert loop.batch.state()['1'].status == text


def test_a_new_loop_of_any_submitter_reduces_only_the_rows_without_a_result(
    loop: Stepping, client: Client, other: Client, sample: Measure
) -> None:
    sample(1, 'water')
    client.wait(loop.step())
    sample(2, 'sds')

    batch = Batch(other, STAGED, label='scan', table=loop.batch.table())
    restarted = Stepping(batch, PAIRS)

    assert list(restarted.step()) == ['2']


def _with_first_transmission(files: Sequence[FileInfo]) -> pd.DataFrame:
    """A row per sample run, each with the first transmission run."""
    transmission = next(f.ref for f in files if f.metadata['role'] == 'transmission')
    return (
        pd.DataFrame.from_records(
            [
                {KEY: str(f.metadata['run']), 'sample': str(f.ref)}
                for f in files
                if f.metadata['role'] == 'sample'
            ]
        )
        .set_index(KEY)
        .assign(transmission=str(transmission))
    )


def test_a_restart_on_the_same_folder_reduces_nothing_again(
    folder: Path, folder_bindings: list[Binding]
) -> None:
    source = replace(PAIRS, rows=_with_first_transmission)

    def loop(client: Client) -> Stepping:
        table = rows_of(client, source)
        batch = Batch(client, PLAIN, label='auto', table=table, persist=True)
        return Stepping(batch, source)

    with open_folder(folder, folder_bindings) as first:
        reduced = loop(first).step()
        first.wait(list(reduced.values()))
    assert sorted(reduced) == ['1', '2', '3']

    with open_folder(folder, folder_bindings) as second:
        assert loop(second).step() == {}


def test_refusals_that_only_submit_finds_are_tried_again_at_every_step(
    client: Client, sample: Measure
) -> None:
    found = client.compute(FIND, params={'sample': sample(1, 'water')})
    client.release(found)
    unknown = found.ref('offset').model_copy(update={'record': '0' * 32})
    offsets = {'2': found.ref('offset'), '3': unknown}
    with_offset = _changed(
        pair, **{k: {'offset': cell_of(r)} for k, r in offsets.items()}
    )
    batch = Batch(client, PLAIN, label='scan', table=rows(client).assign(offset=None))
    loop = Stepping(batch, replace(PAIRS, rows=with_offset, fills=OffsetFills))
    for run, name in [(2, 'sds'), (3, 'dmso'), (4, 'd2o')]:
        sample(run, name)
    refused = {
        '2': f'2: offset: record {found.id} is neither in memory nor persisted',
        '3': f'3: offset: unknown record or accumulator {unknown.record}',
    }

    assert list(loop.step()) == ['1', '4']
    assert loop.submit_errors == refused
    assert batch.state()['2'].status == 'ready'
    assert loop.step() == {}
    assert loop.submit_errors == refused


class Submits:
    """Delegates to a client and counts the calls of ``submit``, at most three."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls > 3:
            raise RuntimeError('submitted again and again')
        return self._client.submit(*args, **kwargs)


def test_a_refusal_that_names_no_row_refuses_every_row_of_the_step(
    files: CorrectedFiles, staged_binding: StagedFunction, sample: Measure
) -> None:
    bind = [function_binding(PLAIN, staged_binding.function)]
    with closing(Workspace(proposal='p1', files=files, bind=bind)) as storeless:
        submits = Submits(Client(storeless, submitter='anna'))
        batch = Batch(submits, PLAIN, label='scan', table=rows(submits), persist=True)  # type: ignore[arg-type]
        loop = Stepping(batch, PAIRS)
        sample(1, 'water')
        sample(2, 'sds')

        assert loop.step() == {}
        assert loop.submit_errors == dict.fromkeys(
            ['1', '2'], 'persisting needs a store, which this workspace lacks'
        )
        assert submits.calls == 1


def test_a_row_whose_cell_is_refused_waits_for_a_person_to_set_it(
    client: Client, sample: Measure
) -> None:
    thickness = {'1': {'thickness': 1.0}, '2': {'thickness': -1.0}}
    loop = _loop(client, _changed(pair, **thickness), ThickFills)
    sample(1, 'water')
    sample(2, 'sds')

    assert list(loop.step()) == ['1']
    assert loop.submit_errors == {}
    assert loop.batch.state()['2'].status == 'incomplete'
    assert loop.step() == {}

    edit(loop.batch, '2', thickness=1.0)

    assert list(loop.step()) == ['2']


def test_a_row_added_by_a_person_is_reduced_by_the_next_step(
    client: Client, sample: Measure
) -> None:
    sample(1, 'water')
    loop = _loop(client)
    edit(loop.batch, 'mine', sample='run:1', transmission='run:1001')

    assert list(loop.step()) == ['1', 'mine']


def test_a_row_whose_key_changes_is_added_and_reduced_under_its_new_key(
    client: Client, sample: Measure, files: CorrectedFiles
) -> None:
    def by_name(files: Sequence[FileInfo]) -> pd.DataFrame:
        return pair(files).set_index('name', drop=False).rename_axis(KEY)

    loop = _loop(client, by_name)
    run = sample(1, 'water')
    client.wait(loop.step())

    files.correct(run, sample='oil')
    files.correct(FileRef(file='uuid:run-1001'), sample='oil')

    assert list(loop.step()) == ['oil']
    assert list(loop.batch.table().index) == ['water', 'oil']


def test_refused_settings_refuse_every_ready_row_without_a_result_until_they_change(
    loop: Stepping, client: Client, sample: Measure
) -> None:
    sample(1, 'water')
    client.wait(loop.step())
    sample(2, 'sds')
    sample(3, 'dmso', partner=False)
    sample(4, 'd2o')

    loop.batch.settings = {'binning': {'bins': 0}}
    assert loop.step() == {}
    assert loop.submit_errors == dict.fromkeys(
        ['2', '4'], 'binning.bins: Input should be greater than or equal to 1'
    )

    loop.batch.settings = SETTINGS
    assert list(loop.step()) == ['2', '4']
    assert loop.submit_errors == {}


def test_a_changed_setting_reduces_no_row_again_and_its_rows_read_settings_changed(
    loop: Stepping, client: Client, sample: Measure
) -> None:
    sample(1, 'water')
    client.wait(loop.step())

    loop.batch.settings = {'binning': {'bins': 3}}
    sample(2, 'sds')

    (record,) = loop.step().values()
    assert record.member == '2'
    assert record.request.params['binning'] == {'bins': 3}
    old = loop.batch.state()['1']
    assert (old.status, old.changed) == ('settings changed', {'binning'})


def test_a_row_reads_the_record_of_its_row_in_a_batch_stepped_before(
    client: Client, sample: Measure
) -> None:
    find = Batch(client, FIND, label='find', table=rows_of(client, SAMPLES))

    def with_offset(files: Sequence[FileInfo]) -> pd.DataFrame:
        found = {k: s.record for k, s in find.state().items() if s.record}
        offsets = {k: {'offset': cell_of(r.ref('offset'))} for k, r in found.items()}
        return _changed(pair, **offsets)(files)

    source = replace(PAIRS, rows=with_offset, fills=OffsetFills)
    table = rows_of(client, source)
    reduce = Batch(
        client, PLAIN, label='reduce', table=table, source_columns=source.source_columns
    )
    loops = [Stepping(find, SAMPLES), Stepping(reduce, source)]
    sample(1, 'water')

    found, reduced = (loop.step() for loop in loops)

    assert reduced['1'].request.params['offset'] == found['1'].ref('offset')
    assert client.wait(reduced['1']) == 'completed'
    assert client.output(reduced['1'], 'total') == 2.0


def test_a_row_whose_submission_raised_runs_at_the_next_step(
    client: Client, sample: Measure
) -> None:
    flaky = Flaky(client)
    loop = _loop(flaky)
    sample(1, 'water')
    flaky.fail = 1
    with pytest.raises(ConnectionError):
        loop.step()

    assert list(loop.step()) == ['1']
    assert loop.step() == {}


def test_a_row_whose_file_cannot_be_read_waits_for_the_next_step(
    loop: Stepping, sample: Measure, fake: FakeFiles
) -> None:
    sample(1, 'water')
    sample(2, 'sds')

    with unreachable(fake, 'resolve', [FileRef(file='uuid:run-2')]):
        first = loop.step()

    assert (list(first), loop.submit_errors) == (['1'], {})
    assert list(loop.step()) == ['2']


def test_two_loops_on_one_label_submit_a_file_once(
    client: Client, sample: Measure
) -> None:
    first, second = _loop(client), _loop(client)
    sample(1, 'water')

    assert list(first.step()) == ['1']
    assert second.step() == {}


# A batch made from a source with the rows from run 3
# on, which follows.


@pytest.fixture
def following(intake: Intake, client: Client, sample: Measure) -> Intake:
    """
    ``intake`` with runs 1 to 4 measured, each with its transmission run,
    and the batch ``a`` of the rows from run 3 on, which follows.
    """
    for run, name in enumerate(['water', 'sds', 'dmso', 'd2o'], start=1):
        sample(run, name)
    intake.create(
        PLAIN.name,
        title='A',
        source='pairs',
        choose=lambda given: given[given.run >= 3],
        label='a',
        follow=True,
    )
    return intake


def seen_keys(definitions: FolderDefinitions) -> frozenset[str]:
    return SOURCE.load(definitions, 'a').seen_keys


def test_a_batch_made_from_a_source_sees_every_row_it_gave(
    following: Intake, client: Client, definitions: FolderDefinitions
) -> None:
    step_on(following, 'a')

    client.wait(client.records(label='a'))
    assert list(following.manager.batch('a').table().index) == ['3', '4']
    assert {r.member for r in client.records(label='a')} == {'3', '4'}
    assert seen_keys(definitions) == {'1', '2', '3', '4'}


def test_a_row_of_a_sample_measured_before_its_transmission_waits_then_is_added(
    following: Intake,
    client: Client,
    fake: FakeFiles,
    sample: Measure,
    definitions: FolderDefinitions,
) -> None:
    sample(5, 'oil', partner=False)

    waits = step_on(following, 'a')
    fake.measure(1005, 1.0, role='transmission', sample='oil')
    adds = step_on(following, 'a')

    assert isinstance(waits, Step)
    assert isinstance(adds, Step)
    assert (waits.incomplete, adds.incomplete) == (('5',), ())
    assert list(following.manager.batch('a').table().index) == ['3', '4', '5']
    assert '5' in {r.member for r in client.records(label='a')}
    assert seen_keys(definitions) == {'1', '2', '3', '4', '5'}


def test_a_row_that_a_person_removes_stays_away(following: Intake) -> None:
    batch = following.manager.batch('a')
    batch.set_table(batch.table().drop('4'))

    step_on(following, 'a')

    assert list(batch.table().index) == ['3']


def test_a_row_added_by_hand_with_a_key_the_source_gives_later_stays_away_once_removed(
    following: Intake, sample: Measure
) -> None:
    batch = following.manager.batch('a')
    edit(batch, '5', sample='uuid:run-1', transmission='uuid:run-1')
    sample(5, 'oil')
    step_on(following, 'a')  # the table has 5: the step adds no row, and sees it
    batch.set_table(batch.table().drop('5'))

    step_on(following, 'a')

    assert list(batch.table().index) == ['3', '4']


def test_a_row_of_a_step_cut_off_before_seen_stays_away_once_removed(
    following: Intake, refusing: Refusing, client: Client, sample: Measure
) -> None:
    sample(5, 'oil')
    refusing.part = 'source'  # as a process that stops after table.json
    with pytest.raises(DefinitionWriteError):
        step_on(following, 'a')
    refusing.part = None
    client.wait(client.records(label='a'))
    step_on(following, 'a')  # the table has 5: the step sees it
    batch = following.manager.batch('a')
    batch.set_table(batch.table().drop('5'))

    step_on(following, 'a')

    assert list(batch.table().index) == ['3', '4']


def test_a_step_whose_seen_keys_are_refused_reduces_its_rows_at_the_next_step(
    following: Intake, refusing: Refusing, client: Client, sample: Measure
) -> None:
    step_on(following, 'a')
    client.wait(client.records(label='a'))
    sample(5, 'oil')
    refusing.part = 'source'
    with pytest.raises(DefinitionWriteError):
        step_on(following, 'a')
    cut_off = {r.member for r in client.records(label='a')}
    refusing.part = None

    done = step_on(following, 'a')

    assert cut_off == {'3', '4'}
    assert list(done.records) == ['5']


class _Refusing(Flaky):
    """A client whose submissions raise ``ValueError``, as a service may."""

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        raise ValueError('the service refused the connection')


def test_a_value_error_of_a_submission_is_not_said_as_one_of_the_source(
    client: Client, definitions: FolderDefinitions, sample: Measure
) -> None:
    manager = BatchManager(_Refusing(client), definitions=definitions)
    intake = Intake(manager, sources=SOURCES)
    intake.create(PLAIN.name, title='A', source='pairs', label='a', follow=True)
    sample(1, 'water')

    with pytest.raises(ValueError, match=r'^the service refused the connection$'):
        step_on(intake, 'a')


def test_a_row_added_by_a_step_whose_submission_raised_stays_away_once_removed(
    client: Client, definitions: FolderDefinitions, sample: Measure
) -> None:
    flaky = Flaky(client)
    intake = Intake(
        BatchManager(flaky, definitions=definitions), sources={'pairs': PAIRS}
    )
    from_pairs(intake, PLAIN.name, title='A', label='a', follow=True)
    sample(1, 'water')
    flaky.fail = 1
    with pytest.raises(ConnectionError):
        step_on(intake, 'a')
    batch = intake.manager.batch('a')
    batch.set_table(batch.table().drop('1'))

    step_on(intake, 'a')

    assert batch.table().empty
    assert seen_keys(definitions) == {'1'}


def test_a_cell_of_another_type_than_its_source_column_is_named_with_the_source(
    client: Client, definitions: FolderDefinitions, sample: Measure
) -> None:
    thick = RowSource(
        _changed(pair, **{'1': {'thickness': 'thick'}}),
        fills=ThickFills,
        notes=PairNotes,
    )
    intake = Intake(
        BatchManager(client, definitions=definitions), sources={'pairs': thick}
    )
    from_pairs(intake, PLAIN.name, title='A', label='a', follow=True)
    sample(1, 'water')

    with pytest.raises(
        ValueError, match=r"the source pairs: .*row '1', column 'thickness'"
    ):
        step_on(intake, 'a')


def test_a_step_after_a_restart_adds_the_rows_that_arrived_meanwhile(
    following: Intake,
    client: Client,
    definitions: FolderDefinitions,
    sample: Measure,
) -> None:
    step_on(following, 'a')
    sample(6, 'oil')
    again = Intake(
        BatchManager(client, definitions=definitions), sources=following.sources
    )

    step_on(again, 'a')

    assert again.following == ('a',)
    assert list(again.manager.batch('a').table().index) == ['3', '4', '6']


def test_a_transmission_measured_again_changes_no_row(
    following: Intake, fake: FakeFiles
) -> None:
    step_on(following, 'a')
    fake.measure(2003, 1.0, role='transmission', sample='dmso')

    step_on(following, 'a')

    assert (
        following.manager.batch('a').table().loc['3', 'transmission'] == 'uuid:run-1003'
    )
    assert following.rows_of('pairs').loc['3', 'transmission'] == 'uuid:run-2003'
