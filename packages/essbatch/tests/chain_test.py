# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A batch whose rows come from the results of another batch: a chain."""

from pathlib import Path

import pytest
from ess.batch import BatchManager, FolderDefinitions, Intake, Range, rows_of
from ess.batch.cli import main
from ess.batch.definition import SOURCE
from ess.batch.frames import with_results
from ess.batch.state import left_to_reduce
from ess.batch.table import KEY, read_text

from ess.apps import Client
from ess.apps.testing import FakeFiles
from ess.spec import FileRef

from .conftest import arrive, intake_on
from .toys import CHAINED, FIND, OFFSET_BY, PAIRS, PLAIN, Measure


def _reduce(intake: Intake, label: str) -> None:
    """Reduce the rows of ``label`` left to reduce, and wait for them."""
    batch = intake.manager.batch(label)
    records = batch.reduce(left_to_reduce(batch.state()))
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

    done = chain.step()

    assert done is not None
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


def test_follow_on_each_batch_in_turn_brings_a_new_run_through_both(
    chain: Intake, sample: Measure, fake: FakeFiles, definitions: FolderDefinitions
) -> None:
    fake.correct(sample(3, 'oil'), by='1')
    client = chain.manager.client

    chain.follow('find')
    found = chain.step()
    assert found is not None
    client.wait(list(found.records.values()))
    chain.follow('chain')
    done = chain.step()

    assert (found.added, done.added if done else None) == (('3',), ('3',))
    assert SOURCE.load(definitions, 'find').seen_keys == {'1', '2', '3'}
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


@pytest.mark.parametrize(
    ('source', 'upstream', 'said'),
    [
        ('offset-by', None, 'reads the results of a batch of the spec find: give'),
        ('pairs', 'find', 'the source pairs reads no batch'),
        ('offset-by', 'nowhere', 'no batch has the label nowhere to read'),
        ('offset-by', 'chain', 'the batch chain is of the spec plain; the source'),
    ],
    ids=['no label', 'label for a source of files', 'no batch', 'another spec'],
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
        chain.step()
    with pytest.raises(ValueError, match='no batch has the label find to read'):
        chain.available_rows('chain')


def test_rows_of_refuses_a_source_that_reads_a_batch_without_its_results(
    client: Client,
) -> None:
    with pytest.raises(ValueError, match='exactly for a source that reads one'):
        rows_of(client, OFFSET_BY)


def test_rows_of_refuses_results_for_a_source_that_reads_no_batch(
    client: Client, chain: Intake
) -> None:
    results = chain.manager.batch('find').shown()[0]

    with pytest.raises(ValueError, match='exactly for a source that reads one'):
        rows_of(client, PAIRS, results)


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
    again = chain.manager.batch('find').reduce(['1'])
    chain.manager.client.wait(list(again.values()))

    batch = chain.manager.batch('chain')
    shown = with_results(batch, batch.state())

    assert shown.loc['2', ['status', 'newer']].tolist() == [
        'done',
        f'offset: row 1 of Find has a newer result {again["1"].id}',
    ]


# Through essbatch, on a folder: ``found`` reads a batch of cli-find.

CHAINED_SOURCES = ['-s', 'cli_toys_batch_files:CHAINED']


@pytest.fixture
def find_template(folder: Path) -> Path:
    path = folder / 'find.yaml'
    path.write_text('spec: {name: cli-find, version: 1}\nblanks: [sample]\n')
    return path


@pytest.fixture
def found(command: list[str], find_template: Path, folder: Path) -> list[str]:
    """The folder with the batch ``find`` of every sample run, reduced; the command."""
    given = [*command, *CHAINED_SOURCES]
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


def test_essbatch_follow_on_each_batch_in_turn_reduces_a_run_that_arrives(
    found: list[str], cli_template: Path, folder: Path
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
    assert main([*found, 'follow', '-l', 'chain', '--steps', '1']) == 0

    with intake_on(folder) as intake:
        records = intake.manager.client.records(label='chain')
        assert sorted(r.member for r in records) == ['1', '2', '3', '5']


def test_essbatch_sources_lists_the_spec_that_a_source_reads(
    folder: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    assert main(['-w', str(folder), *CHAINED_SOURCES, 'sources']) == 0

    assert capsys.readouterr().out.splitlines()[2] == (
        'found,sample offset,cli-find,A row per sample run whose offset is found.'
    )


def test_essbatch_refuses_upstream_without_source(
    command: list[str], cli_template: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reduce = [str(cli_template), '--upstream', 'find', '-l', 'x']

    with pytest.raises(SystemExit):
        main([*command, *CHAINED_SOURCES, 'reduce', *reduce])

    assert '--upstream names the batch that --source reads' in capsys.readouterr().err


def test_essbatch_refuses_a_source_that_reads_a_batch_without_upstream(
    found: list[str],
    cli_template: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reduce = [str(cli_template), '--source', 'found', '-l', 'chain']

    assert main([*found, 'reduce', *reduce]) == 2

    assert 'reads the results of a batch of the spec cli-find' in (
        capsys.readouterr().err
    )
    assert FolderDefinitions(folder).labels() == ['find']
