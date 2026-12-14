# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""LoKI's row sources on plain data, and its batches on the coda file."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import (
    Batch,
    BatchManager,
    FolderDefinitions,
    Intake,
    files_table,
    frames,
    read_of,
    rows_of,
)
from ess.batch.export import export_source_name
from ess.batch.source import can_fill, can_read, outputs_read
from ess.batch.table import dtypes
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.batch import (
    MEASURED_RUNS,
    RUNS,
    SOURCES,
    SUBTRACTED,
    IofQRead,
    RunsRead,
    SamplesRead,
    pair_by_sample,
    per_run,
    run_range,
    subtracted,
)
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.specs import (
    BANK_HISTOGRAM,
    IOFQ,
    RUN_SUMMARY,
    SUBTRACT,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, Template, file, local
from ess.spec import FileRef

type Info = tuple[FileRef, dict[str, object]]


def info(run: int, **metadata: object) -> Info:
    return FileRef(file=f'uuid:{run}'), {'run': run, **metadata}


def runs_of(files: list[Info]) -> pd.DataFrame:
    """The rows that ``runs`` makes of ``files``: the batch of the runs."""
    (table,) = RUNS.reads.values()
    return per_run(files_table(dict(files), table.metadata))


def measured(files: list[Info]) -> pd.DataFrame:
    """The rows that ``measured-runs`` makes of the batch of the runs of ``files``."""
    return pair_by_sample(read_of(RunsRead, runs_of(files)))


def test_a_column_of_iofq_has_the_dtype_of_its_parameter() -> None:
    assert dtypes(IofQParams) == {
        'run': 'string',
        'transmission': 'string',
        'empty_beam': 'string',
        'direct_beam': 'string',
        'beam_centre': 'object',
        'wavelength': 'object',
        'wavelength_bands': 'Int64',
        'q': 'object',
        'corrections': 'object',
        'banks': 'object',
    }


def test_a_run_is_a_row_in_the_order_measured_keyed_by_its_run_number() -> None:
    rows = runs_of([info(70002), info(70001), info(9)])

    assert rows.index.tolist() == ['9', '70001', '70002']
    assert rows['run'].tolist() == ['uuid:9', 'uuid:70001', 'uuid:70002']


def test_a_run_of_two_files_is_a_row_per_file_keyed_by_the_file() -> None:
    files = [
        (FileRef(file=f'pid:p/{f}'), {'run': run})
        for f, run in zip('abc', '112', strict=True)
    ]

    assert runs_of(files).index.tolist() == ['pid:p/a', 'pid:p/b', '2']


def test_the_run_range_of_a_batch_leaves_out_the_rows_keyed_by_a_file() -> None:
    files = [
        (FileRef(file=f'pid:p/{f}'), {'run': run})
        for f, run in zip('abcd', '1123', strict=True)
    ]

    assert run_range(runs_of(files)) == 'runs 2\N{EN DASH}3'
    assert run_range(runs_of(files[:3])) == 'run 2'
    assert run_range(runs_of(files[:2])) == 'no runs'


def test_a_file_without_a_run_number_comes_last_keyed_by_the_file() -> None:
    rows = runs_of([(FileRef(file='uuid:x'), {}), info(2)])

    assert rows.index.tolist() == ['2', 'uuid:x']


def test_the_name_role_sample_and_can_of_a_run_are_taken_from_its_metadata() -> None:
    rows = runs_of(
        [
            info(1, title='water in can A', role='sample', sample='water', can=2),
            info(2, role='background', sample='can A', can=''),
        ]
    )

    assert rows.astype(object).where(rows.notna(), None).to_dict('index') == {
        '1': {
            'run': 'uuid:1',
            'name': 'water in can A',
            'role': 'sample',
            'sample': 'water',
            'can': '2',
        },
        '2': {
            'run': 'uuid:2',
            'name': None,
            'role': 'background',
            'sample': 'can A',
            'can': None,
        },
    }


def test_a_sample_run_pairs_with_the_last_transmission_run_of_its_sample() -> None:
    rows = measured(
        [
            info(1, role='sample', sample='water'),
            info(2, role='transmission', sample='water'),
            info(3, role='transmission', sample='water'),
            info(4, role='transmission', sample='sds'),
        ]
    )

    assert rows.to_dict('index') == {
        '1': {
            'name': 'water',
            'role': 'sample',
            'run': 'uuid:1',
            'transmission': 'uuid:3',
        }
    }


def test_measured_runs_are_samples_and_cans_with_their_role() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(2, role='transmission', sample='can'),
        info(3, role='sample', sample='water'),
        info(4, role='transmission', sample='water'),
        info(5, role='transmission'),
    ]

    assert measured(files).to_dict('index') == {
        '1': {
            'name': 'can',
            'role': 'background',
            'run': 'uuid:1',
            'transmission': 'uuid:2',
        },
        '3': {
            'name': 'water',
            'role': 'sample',
            'run': 'uuid:3',
            'transmission': 'uuid:4',
        },
    }


def test_the_last_transmission_run_does_not_depend_on_the_order_of_the_runs() -> None:
    runs = read_of(
        RunsRead,
        runs_of(
            [
                info(10, role='sample', sample='water'),
                info(9, role='transmission', sample='water'),
                info(11, role='transmission', sample='water'),
                info(2, role='sample', sample='water'),
            ]
        ),
    )

    rows = pair_by_sample(runs)

    pd.testing.assert_frame_equal(rows, pair_by_sample(runs.iloc[::-1]))
    assert rows['transmission'].to_dict() == {'2': 'uuid:11', '10': 'uuid:11'}


def test_a_measured_run_is_keyed_as_its_row_in_the_batch_of_the_runs() -> None:
    rows = measured(
        [
            info(342, role='sample', sample='water'),
            (FileRef(file='uuid:x'), {'role': 'sample', 'sample': 'oil'}),
        ]
    )

    assert list(rows.index) == ['342', 'uuid:x']


def test_a_sample_measured_twice_has_two_rows() -> None:
    rows = measured(
        [info(1, role='sample', sample='w'), info(2, role='sample', sample='w')]
    )

    assert list(rows.index) == ['1', '2']


@pytest.mark.parametrize(
    'files',
    [
        [info(1, role='sample')],
        [info(1, role='sample', sample='w')],
    ],
)
def test_a_sample_run_without_a_partner_has_an_empty_cell(
    files: list[Info],
) -> None:
    assert pd.isna(measured(files).at['1', 'transmission'])


def test_other_runs_make_no_row() -> None:
    assert measured([info(1, role='transmission'), info(2)]).empty


def iofq_read(*done: str) -> pd.DataFrame:
    """The I(Q) read of a batch of I(Q) whose rows ``done`` have records ``r<key>``."""
    table = pd.DataFrame(index=pd.Index(['1', '2', '4', '5', '7'], name='key'))
    return read_of(
        IofQRead,
        table,
        outputs_read(IofQRead, IOFQ),
        {key: f'r{key}' for key in done},
    )


def samples(files: list[Info]) -> pd.DataFrame:
    """What ``subtracted`` reads of the batch of the runs of ``files``."""
    return read_of(SamplesRead, runs_of(files))


def test_subtracted_pairs_each_sample_done_with_the_iofq_of_its_can() -> None:
    runs = samples(
        [
            info(1, role='background', sample='can'),
            info(4, role='sample', sample='water', can='1'),
            info(5, role='sample', sample='sds', can='1'),
            info(7, role='sample', sample='dmso', can='1'),
        ]
    )

    rows = subtracted(runs, iofq_read('1', '4', '5'))

    assert rows.to_dict('index') == {
        '4': {
            'name': 'water',
            'can': '1',
            'sample': 'r4.iofq',
            'background': 'r1.iofq',
        },
        '5': {'name': 'sds', 'can': '1', 'sample': 'r5.iofq', 'background': 'r1.iofq'},
    }


@pytest.mark.parametrize(
    ('can', 'done'),
    [(None, ('1', '4')), ('1', ('4',)), ('2', ('1', '4'))],
    ids=['no can', 'can not done', 'can not in the batch read'],
)
def test_subtracted_leaves_the_background_empty_until_the_can_is_done(
    can: str | None, done: tuple[str, ...]
) -> None:
    sample = {} if can is None else {'can': can}
    runs = samples([info(1, role='background'), info(4, role='sample', **sample)])

    rows = subtracted(runs, iofq_read(*done))

    assert rows.at['4', 'sample'] == 'r4.iofq'
    assert pd.isna(rows.at['4', 'background'])


def test_subtracted_takes_the_role_and_the_can_from_the_batch_of_the_runs() -> None:
    read = iofq_read('1', '2', '4')
    runs = samples([info(1), info(2), info(4, role='sample', can='1')])
    runs.loc['4', 'can'] = '2'

    assert subtracted(runs, read).at['4', 'background'] == 'r2.iofq'
    runs.loc['4', 'role'] = 'background'
    assert subtracted(runs, read).empty


def test_an_export_of_subtracted_is_described_by_the_runs_of_sample_and_can() -> None:
    source = LOKI.export_sources[export_source_name(SUBTRACT.name)]
    results = pd.DataFrame(
        {'result': ['r4.subtracted'], 'name': [None], 'can': ['1']},
        index=pd.Index(['4'], name='key'),
    )

    rows = source.rows(results=results)

    assert rows.at['4', 'about'] == 'Sample 4, can subtracted 1'


def test_runs_fill_the_summary_and_the_bank_histogram() -> None:
    assert can_fill(RUNS, RUN_SUMMARY)
    assert can_fill(RUNS, BANK_HISTOGRAM)


def test_measured_runs_fill_iofq_whose_iofq_subtracted_reads_to_fill_subtract() -> None:
    assert can_fill(MEASURED_RUNS, IOFQ)
    assert can_fill(SUBTRACTED, SUBTRACT)
    assert outputs_read(IofQRead, IOFQ) == {'iofq': 'iofq'}
    assert not can_read(IofQRead, SUBTRACT, ())


def test_the_batch_of_the_runs_has_the_columns_that_the_other_sources_read() -> None:
    columns = set(RUNS.fills.model_fields) | set(RUNS.notes.model_fields)

    assert can_read(RunsRead, RUN_SUMMARY, columns)
    assert can_read(SamplesRead, RUN_SUMMARY, columns)


def test_the_source_gives_its_columns_without_files(tmp_path: Path) -> None:
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        runs = read_of(RunsRead, rows_of(client, RUNS))
        table = rows_of(client, MEASURED_RUNS, {'runs': runs})
        batch = Batch(client, IOFQ, label='iofq', table=table)

    assert batch.parameter_columns == ('run', 'transmission')


def test_a_role_edited_in_the_batch_of_the_runs_reaches_the_rows_made_later(
    tmp_path: Path,
) -> None:
    (tmp_path / 'raw').mkdir()
    listed = [
        {'file': f'raw/{r}.nxs', 'run': r, 'kind': 'raw', 'sample': 'water'}
        | ({'role': role} if role else {})
        for r, role in ((1, 'sample'), (2, 'transmission'), (3, None))
    ]
    for row in listed:
        (tmp_path / row['file']).touch()
    files = FolderFiles(tmp_path, listed)
    with local(proposal='p1', files=files, bind=BINDINGS) as client:
        intake = Intake(
            BatchManager(client, definitions=FolderDefinitions(tmp_path)),
            sources=SOURCES,
        )
        runs = intake.create(RUN_SUMMARY.name, title='Runs', source='runs')
        upstream = {'runs': runs.label}
        before = intake.rows_of('measured-runs', upstream)
        table = runs.table()
        table.loc['3', 'role'] = 'sample'
        runs.set_table(table)
        after = intake.rows_of('measured-runs', upstream)

    assert before.index.tolist() == ['1']
    assert after['role'].to_dict() == {'1': 'sample', '3': 'sample'}
    assert after.at['3', 'transmission'] == table.at['2', 'run']


@pytest.fixture(scope='module')
def oil_file(coda_file: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The coda file as run 4, with only the events of its first four pulses."""
    path = tmp_path_factory.mktemp('oil') / 'oil.hdf'
    copy_run(coda_file, path, pulses=4, run='4')
    return path


@pytest.fixture
def client(
    coda_file: Path,
    can_file: Path,
    beam_file: Path,
    oil_file: Path,
    direct_beam: Path,
) -> Iterator[Client]:
    """
    Two sample runs, 1 with the can 2 and 4 with the can 3, and no transmission
    run.
    """
    table = [
        {'file': str(coda_file), 'run': 1, 'role': 'sample', 'sample': 'water'}
        | {'can': 2},
        {'file': str(can_file), 'run': 2, 'role': 'background', 'sample': 'can A'},
        {'file': str(beam_file), 'run': 3, 'role': 'background', 'sample': 'can B'},
        {'file': str(oil_file), 'run': 4, 'role': 'sample', 'sample': 'oil'}
        | {'can': 3},
        {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
    ]
    with local(
        proposal='p1', files=FolderFiles(coda_file.parent, table), bind=BINDINGS
    ) as client:
        yield client


def test_a_batch_of_subtracted_reads_the_iofq_of_samples_and_cans_of_another(
    client: Client, direct_beam: Path, beam_centre: BeamCentre
) -> None:
    settings = {
        'empty_beam': file(run=1),
        'direct_beam': file(path=direct_beam),
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
        'beam_centre': beam_centre.model_dump(),
        'banks': ['loki_detector_0', 'loki_detector_1'],
    }
    runs = rows_of(client, RUNS)
    # Run 1 is the transmission run of each row: the role of a raw file only
    # narrows what pairs and what a form offers.
    iofq = frames.reduce_table(
        client,
        Template(IOFQ, params=settings),
        rows_of(client, MEASURED_RUNS, {'runs': read_of(RunsRead, runs)}).assign(
            transmission='run:1'
        ),
        label='iofq',
        staged=True,
    )
    done_iofq = iofq['record'][iofq['status'] == 'done'].to_dict()
    read = {
        'runs': read_of(SamplesRead, runs),
        'iofq': read_of(IofQRead, iofq, outputs_read(IofQRead, IOFQ), done_iofq),
    }
    table = rows_of(client, SUBTRACTED, read)

    done = frames.reduce_table(client, Template(SUBTRACT), table, label='subtracted')

    assert list(iofq['status']) == ['done'] * 4
    assert list(done['status']) == ['done'] * 2
    records = client.records(ids=list(done['record']))
    result = {
        key: client.output(record, 'iofq')
        for key, record in zip(done.index, records, strict=True)
    }
    assert result['1'].intensity.sizes == {'Q': 100}
    assert {key: q.background_run for key, q in result.items()} == {'1': '2', '4': '3'}
