# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A batch whose rows come from the results of another batch: a chain."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from ess.batch import (
    BatchManager,
    FileInfo,
    FolderDefinitions,
    Intake,
    Range,
    rows_of,
)
from ess.batch.auto import Step
from ess.batch.cli import main
from ess.batch.definition import SOURCE
from ess.batch.frames import with_results
from ess.batch.state import left_to_reduce
from ess.batch.table import KEY, read_text

from ess.apps import Client
from ess.apps.testing import FakeFiles
from ess.spec import FileRef

from .conftest import arrive, intake_on, with_app
from .toys import (
    CHAINED,
    FIND,
    OFFSET_BY,
    PAIRS,
    PLAIN,
    Measure,
    edit,
    offset_by,
    step_on,
)


def _reduce(intake: Intake, label: str) -> None:
    """Reduce the rows of ``label`` left to reduce, and wait for them."""
    batch = intake.manager.batch(label)
    records = batch.reduce(left_to_reduce(batch.state()))
    intake.manager.client.wait(list(records.values()))


def _reduce_again(intake: Intake, label: str, key: str) -> None:
    """Reduce the row ``key`` of ``label`` again, and wait for it."""
    records = intake.manager.batch(label).reduce([key])
    intake.manager.client.wait(list(records.values()))


def _record(intake: Intake, label: str, key: str) -> str:
    """The ID of the result of row ``key`` of ``label``."""
    record = intake.manager.batch(label).state()[key].record
    assert record is not None
    return record.id


@pytest.fixture
def runs(sample: Measure, fake: FakeFiles) -> dict[int, FileRef]:
    """Sample runs 1 and 2; run 2 takes its offset by run 1, run 1 by none."""
    measured = {run: sample(run, name) for run, name in [(1, 'water'), (2, 'sds')]}
    fake.correct(measured[2], by='1')
    return measured


@pytest.fixture
def chain(manager: BatchManager, runs: dict[int, FileRef]) -> Intake:
    """
    An intake of ``CHAINED`` with the batch ``find`` of runs 1 and 2, reduced,
    and the batch ``chain`` of ``PLAIN`` that reads it.
    """
    intake = Intake(manager, sources=CHAINED)
    intake.create(FIND.name, title='Find', source='samples', label='find')
    _reduce(intake, 'find')
    intake.create(
        PLAIN.name, title='Chain', source='offset-by', label='chain', upstream='find'
    )
    return intake


def test_a_row_reads_the_result_of_the_row_that_its_metadata_names(
    chain: Intake,
) -> None:
    table = chain.manager.batch('chain').table()

    assert list(table.index) == ['2']
    assert table.loc['2', 'offset'] == f'{_record(chain, "find", "1")}.offset'
    assert chain.available_rows('chain')['incomplete'].to_dict() == {'1': True}


def test_a_row_waits_for_a_cell_that_the_files_fill_later(
    chain: Intake, runs: dict[int, FileRef], fake: FakeFiles
) -> None:
    chain.follow('chain')
    fake.correct(runs[1], by='2')

    done = step_on(chain, 'chain')

    assert done.added == ('1',)
    chain.manager.client.wait(list(done.records.values()))
    assert chain.manager.batch('chain').state()['1'].status == 'done'


def test_a_row_arrives_only_once_its_row_of_the_batch_read_is_done(
    chain: Intake, sample: Measure, fake: FakeFiles
) -> None:
    fake.correct(sample(3, 'oil'), by='1')
    chain.add_rows('find', ['3'])
    before = chain.rows_of('offset-by', upstream='find')

    _reduce(chain, 'find')

    assert '3' not in before.index
    assert '3' in chain.rows_of('offset-by', upstream='find').index


def test_a_source_receives_a_cell_per_output_read_of_each_row_done(
    chain: Intake, sample: Measure
) -> None:
    sample(3, 'oil')
    chain.add_rows('find', ['3'])  # not reduced
    received = []

    def recording(files: Sequence[FileInfo], read: pd.DataFrame) -> pd.DataFrame:
        received.append(read)
        return offset_by(files, read)

    source = replace(OFFSET_BY, rows=recording)
    Intake(chain.manager, sources={'recording': source}).rows_of('recording', 'find')

    offsets = [f'{_record(chain, "find", key)}.offset' for key in ('1', '2')]
    pd.testing.assert_frame_equal(
        received[0],
        pd.DataFrame(
            {'offset': pd.array(offsets, dtype='string')},
            index=pd.Index(['1', '2'], name=KEY, dtype='string'),
        ),
    )


class _Finishing:
    """A client whose submissions return once their reductions ended."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        submitted = self._client.submit(*args, **kwargs)
        self._client.wait(list(submitted.values()))  # by key, as a batch submits
        return submitted


def test_a_step_steps_the_batch_read_first_so_a_new_run_goes_through_both(
    chain: Intake,
    client: Client,
    definitions: FolderDefinitions,
    sample: Measure,
    fake: FakeFiles,
) -> None:
    finishing = Intake(
        BatchManager(_Finishing(client), definitions=definitions), sources=CHAINED
    )
    finishing.follow('chain')
    finishing.follow('find')
    fake.correct(sample(3, 'oil'), by='1')

    done = finishing.step()

    assert finishing.following == ('find', 'chain')  # not by label
    added = [(k, step.added) for k, step in done.items() if isinstance(step, Step)]
    assert added == [('find', ('3',)), ('chain', ('3',))]
    assert SOURCE.load(definitions, 'chain').seen_keys == {'2', '3'}


def test_the_batch_read_is_stored_and_read_after_a_restart(
    chain: Intake,
    client: Client,
    definitions: FolderDefinitions,
    runs: dict[int, FileRef],
    fake: FakeFiles,
) -> None:
    fake.correct(runs[1], by='2')
    again = Intake(BatchManager(client, definitions=definitions), sources=CHAINED)

    again.add_rows('chain', ['1'])

    assert SOURCE.load(definitions, 'chain').upstream == 'find'
    assert SOURCE.load(definitions, 'find').upstream is None
    assert list(again.manager.batch('chain').table().index) == ['2', '1']


def test_a_batch_states_the_batch_that_its_source_reads(chain: Intake) -> None:
    assert chain.upstream('chain') == 'find'
    assert chain.upstream('find') is None
    with pytest.raises(KeyError):
        chain.upstream('nowhere')


@pytest.mark.parametrize(
    ('source', 'upstream', 'said'),
    [
        ('offset-by', None, 'reads the results of a batch: give its label'),
        ('pairs', 'find', 'the source pairs reads no batch'),
        ('offset-by', 'nowhere', 'no batch has the label nowhere to read'),
        (
            'offset-by',
            'chain',
            'the source offset-by cannot read the batch chain: no output of plain '
            'fits offset',
        ),
    ],
    ids=['no label', 'label for a source of files', 'no batch', 'no output fits'],
)
def test_a_batch_read_that_does_not_fit_the_source_is_refused_and_nothing_made(
    chain: Intake, source: str, upstream: str | None, said: str
) -> None:
    with pytest.raises(ValueError, match=said):
        chain.create(
            PLAIN.name, title='New', source=source, label='new', upstream=upstream
        )

    assert set(chain.manager.headers()) == {'find', 'chain'}


def test_a_removed_batch_read_is_named_by_each_listing(chain: Intake) -> None:
    chain.follow('chain')
    chain.manager.remove('find')

    with pytest.raises(ValueError, match='no batch has the label find to read'):
        step_on(chain, 'chain')
    with pytest.raises(ValueError, match='no batch has the label find to read'):
        chain.available_rows('chain')


def test_rows_of_refuses_a_source_that_reads_a_batch_without_its_results(
    client: Client,
) -> None:
    with pytest.raises(ValueError, match='exactly for a source that reads a batch'):
        rows_of(client, OFFSET_BY)


def test_rows_of_refuses_results_for_a_source_that_reads_no_batch(
    client: Client, chain: Intake
) -> None:
    read = pd.DataFrame({'offset': ['r1.offset']}, index=pd.Index(['1'], name=KEY))
    with pytest.raises(ValueError, match='exactly for a source that reads a batch'):
        rows_of(client, PAIRS, read)


def test_a_new_batch_of_the_rows_that_arrive_later_takes_none_now(
    chain: Intake,
) -> None:
    batch = chain.create(
        PLAIN.name,
        title='Later',
        source='offset-by',
        upstream='find',
        choose=Range(later=True),
    )

    assert batch.table().empty
    assert SOURCE.load(chain.manager.definitions, batch.label).seen_keys == {'2'}


def test_a_row_names_a_newer_result_of_the_row_it_reads_and_stays_done(
    chain: Intake,
) -> None:
    _reduce(chain, 'chain')
    _reduce_again(chain, 'find', '1')

    batch = chain.manager.batch('chain')
    shown = with_results(batch, batch.state())

    assert shown.loc['2', ['status', 'newer']].tolist() == [
        'done',
        f'offset: row 1 of Find has a newer result {_record(chain, "find", "1")}',
    ]


@pytest.fixture
def done(chain: Intake) -> Intake:
    """``chain`` with its row 2 reduced and a person's thickness 2.0 in it."""
    batch = chain.manager.batch('chain')
    batch.make_column('thickness')
    edit(batch, '2', thickness=2.0)
    _reduce(chain, 'chain')
    return chain


def test_a_row_replaced_after_a_newer_result_reads_it_and_is_outdated(
    done: Intake,
) -> None:
    _reduce_again(done, 'find', '1')
    newer = _record(done, 'find', '1')

    changed = done.changed_rows('chain')
    done.add_rows('chain', ['2'], replace=True)

    batch = done.manager.batch('chain')
    assert changed[['offset', 'changed']].to_dict('index') == {
        '2': {'offset': f'{newer}.offset', 'changed': 'offset'}
    }
    assert batch.table().loc['2', ['offset', 'thickness']].tolist() == [
        f'{newer}.offset',
        2.0,
    ]
    assert batch.state()['2'].status == 'outdated'
    assert left_to_reduce(batch.state()) == ['2']
    assert done.changed_rows('chain').empty


def test_a_replaced_row_reduced_again_names_no_newer_result(done: Intake) -> None:
    _reduce_again(done, 'find', '1')
    done.add_rows('chain', ['2'], replace=True)

    _reduce(done, 'chain')

    batch = done.manager.batch('chain')
    shown = with_results(batch, batch.state())
    assert shown.loc['2', ['status', 'newer']].tolist() == ['done', '']


def test_a_row_replaced_after_its_files_name_another_row_read_reads_that_row(
    done: Intake, runs: dict[int, FileRef], fake: FakeFiles
) -> None:
    fake.correct(runs[2], by='2')  # as a new can named in a run table

    assert done.changed_rows('chain')['changed'].to_dict() == {'2': 'offset'}
    done.add_rows('chain', ['2'], replace=True)

    table = done.manager.batch('chain').table()
    assert table.loc['2', 'offset'] == f'{_record(done, "find", "2")}.offset'


def test_follow_does_not_reduce_a_replaced_row(done: Intake) -> None:
    _reduce_again(done, 'find', '1')
    done.add_rows('chain', ['2'], replace=True)
    done.follow('chain')

    step = step_on(done, 'chain')

    assert step.records == {}
    assert done.manager.batch('chain').state()['2'].status == 'outdated'


def test_rows_the_source_makes_as_the_batch_has_them_or_no_longer_are_not_changed(
    done: Intake, runs: dict[int, FileRef], fake: FakeFiles
) -> None:
    assert done.changed_rows('chain').empty
    _reduce_again(done, 'find', '1')
    fake.correct(runs[2], exclude=True)

    assert done.changed_rows('chain').empty


@pytest.mark.parametrize(
    ('key', 'said'),
    [
        ('9', r"the source offset-by makes no rows \['9'\]"),
        ('1', r"the batch has no rows \['1'\] to replace"),
        (
            '2',
            'makes these rows incomplete now, so nothing is replaced: 2 has no offset',
        ),
    ],
    ids=['not made by the source', 'not in the batch', 'incomplete'],
)
def test_a_row_that_cannot_be_replaced_is_refused_and_nothing_changes(
    done: Intake, runs: dict[int, FileRef], fake: FakeFiles, key: str, said: str
) -> None:
    fake.correct(runs[2], by='7')  # a run without a row read: no offset
    before = done.manager.batch('chain').table()

    with pytest.raises(ValueError, match=said):
        done.add_rows('chain', [key], replace=True)

    pd.testing.assert_frame_equal(done.manager.batch('chain').table(), before)


# Through essbatch, on a folder: ``found`` reads a batch of cli-find.


@pytest.fixture
def find_template(folder: Path) -> Path:
    path = folder / 'find.yaml'
    path.write_text('spec: {name: cli-find, version: 1}\nblanks: [sample]\n')
    return path


@pytest.fixture
def found(command: list[str], find_template: Path, folder: Path) -> list[str]:
    """The folder with the batch ``find`` of every sample run, reduced; the command."""
    given = with_app(folder, 'CHAINED_APP')
    find = [str(find_template), '--source', 'pairs', '-l', 'find']
    assert main([*given, 'reduce', *find]) == 0
    return given


def test_essbatch_makes_a_batch_of_the_rows_that_read_another(
    found: list[str], cli_template: Path, folder: Path
) -> None:
    rows, done = folder / 'rows.csv', folder / 'chain.csv'
    assert main([*found, 'rows', 'found', '--upstream', 'find', '-o', str(rows)]) == 0
    chain = [
        str(cli_template),
        '--source',
        'found',
        '--upstream',
        'find',
        '-l',
        'chain',
    ]

    assert main([*found, 'reduce', *chain, '-o', str(done)]) == 0

    with intake_on(folder) as intake:
        records = {r.member: r.id for r in intake.manager.client.records(label='find')}
    offsets = read_text(rows).set_index(KEY)['offset'].to_dict()
    assert offsets == {k: f'{records[k]}.offset' for k in ['1', '2', '3']}
    assert set(read_text(done)['status']) == {'done'}


def test_essbatch_show_names_a_newer_result_of_the_row_read(
    found: list[str], cli_template: Path, folder: Path
) -> None:
    chain = [str(cli_template), '--source', 'found', '--upstream', 'find']
    assert main([*found, 'reduce', *chain, '-l', 'chain']) == 0
    assert main([*found, 'reduce', '-l', 'find']) == 0
    out = folder / 'chain.csv'

    assert main([*found, 'show', '-l', 'chain', '-o', str(out)]) == 0

    with intake_on(folder) as intake:
        records = intake.manager.batch('find').state()
    shown = read_text(out).set_index(KEY)
    assert set(shown['status']) == {'done'}
    assert shown['newer'].to_dict() == {
        k: f'offset: row {k} of find has a newer result {s.record.id}'
        for k, s in records.items()
        if s.record is not None
    }


def test_essbatch_replaces_the_rows_that_read_a_result_reduced_again(
    found: list[str], cli_template: Path, folder: Path
) -> None:
    chain = [str(cli_template), '--source', 'found', '--upstream', 'find']
    assert main([*found, 'reduce', *chain, '-l', 'chain']) == 0
    assert main([*found, 'reduce', '-l', 'find']) == 0
    changed, added, shown = (folder / f'{n}.csv' for n in ('changed', 'added', 'shown'))
    available = ['available', '-l', 'chain', '--changed', '-o', str(changed)]
    replace = ['add', '-l', 'chain', '--replace', '1', '3', '-o', str(added)]

    assert main([*found, *available]) == 0
    assert main([*found, *replace]) == 0
    assert main([*found, 'reduce', '-l', 'chain', '--remaining']) == 0
    assert main([*found, 'show', '-l', 'chain', '-o', str(shown)]) == 0

    assert read_text(changed).set_index(KEY)['changed'].to_dict() == {
        '1': 'offset',
        '2': 'offset',
        '3': 'offset',
    }
    assert set(read_text(added)['status']) == {'outdated'}
    newer = read_text(shown).set_index(KEY)['newer'].to_dict()
    assert [k for k, said in newer.items() if said] == ['2']


def test_essbatch_follow_steps_both_batches_of_a_chain(
    found: list[str],
    cli_template: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chain = [
        str(cli_template),
        '--source',
        'found',
        '--upstream',
        'find',
        '-l',
        'chain',
    ]
    assert main([*found, 'reduce', *chain]) == 0
    arrive(folder, 5)

    assert main([*found, 'follow', '-l', 'find', '--steps', '1']) == 0
    capsys.readouterr()

    assert main([*found, 'follow', '-l', 'chain', '--steps', '1']) == 0

    assert 'following find, chain: a step every 5 s' in capsys.readouterr().err
    with intake_on(folder) as intake:
        records = intake.manager.client.records(label='chain')
        assert sorted(r.member for r in records) == ['1', '2', '3', '5']


def test_essbatch_sources_lists_the_spec_that_a_source_reads_once_for_its_versions(
    folder: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    assert main([*with_app(folder, 'FIND_TWICE'), 'sources']) == 0

    assert capsys.readouterr().out.splitlines()[2] == (
        'found,sample offset,cli-find,A row per sample run whose offset is found.'
    )


def test_essbatch_refuses_upstream_without_source(
    command: list[str],
    folder: Path,
    cli_template: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reduce = [str(cli_template), '--upstream', 'find', '-l', 'x']

    with pytest.raises(SystemExit):
        main([*with_app(folder, 'CHAINED_APP'), 'reduce', *reduce])

    assert '--upstream names the batch that --source reads' in capsys.readouterr().err


def test_essbatch_refuses_a_source_that_reads_a_batch_without_upstream(
    found: list[str],
    cli_template: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reduce = [str(cli_template), '--source', 'found', '-l', 'chain']

    assert main([*found, 'reduce', *reduce]) == 2

    assert 'the source found reads the results of a batch: give its label' in (
        capsys.readouterr().err
    )
    assert FolderDefinitions(folder).labels() == ['find']
