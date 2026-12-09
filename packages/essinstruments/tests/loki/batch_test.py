# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""LoKI's pairing on plain data, and its batch on the coda file."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import (
    Batch,
    BatchManager,
    FolderDefinitions,
    RowSource,
    files_table,
    frames,
    read_of,
    rows_of,
)
from ess.batch.source import can_fill, can_read, outputs_read
from ess.batch.table import dtypes
from ess.batch.writing import Writing
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.batch import MEASURED_RUNS, SUBTRACTED, pair_by_sample
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.specs import (
    IOFQ,
    SUBTRACT,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, Template, file, local
from ess.spec import FileRef

type Info = tuple[FileRef, dict[str, object]]


def info(run: int, **metadata: object) -> Info:
    return FileRef(file=f'uuid:{run}'), {'run': run, **metadata}


def table(files: list[Info], source: RowSource = MEASURED_RUNS) -> pd.DataFrame:
    """The files table that ``source`` receives of ``files``."""
    return files_table(dict(files), source.metadata)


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


def test_a_sample_run_pairs_with_the_last_transmission_run_of_its_sample() -> None:
    rows = pair_by_sample(
        table(
            [
                info(1, role='sample', sample='water'),
                info(2, role='transmission', sample='water'),
                info(3, role='transmission', sample='water'),
                info(4, role='transmission', sample='sds'),
            ]
        )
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

    assert MEASURED_RUNS.rows(table(files)).to_dict('index') == {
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


def test_the_rows_do_not_depend_on_the_order_the_files_are_listed_in() -> None:
    files = [
        info(10, role='sample', sample='water'),
        info(9, role='transmission', sample='water'),
        info(11, role='transmission', sample='water'),
        info(2, role='sample', sample='water'),
    ]

    rows = pair_by_sample(table(files))

    pd.testing.assert_frame_equal(rows, pair_by_sample(table(files[::-1])))
    assert rows['transmission'].to_dict() == {'2': 'uuid:11', '10': 'uuid:11'}


def test_a_row_is_keyed_by_its_run_or_by_its_file_without_one() -> None:
    rows = pair_by_sample(
        table(
            [
                info(342, role='sample', sample='water'),
                (FileRef(file='uuid:x'), {'role': 'sample', 'sample': 'oil'}),
            ]
        )
    )

    assert list(rows.index) == ['342', 'uuid:x']


def test_a_sample_measured_twice_has_two_rows() -> None:
    rows = pair_by_sample(
        table([info(1, role='sample', sample='w'), info(2, role='sample', sample='w')])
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
    assert pd.isna(pair_by_sample(table(files)).at['1', 'transmission'])


def test_other_runs_make_no_row() -> None:
    assert pair_by_sample(table([info(1, role='transmission'), info(2)])).empty


def iofq_read(*done: str) -> pd.DataFrame:
    """The I(Q) read of the rows ``done`` of a batch of I(Q), of records ``r<key>``."""
    return pd.DataFrame(
        {'iofq': [f'r{k}.iofq' for k in done]}, index=pd.Index(done, name='key')
    )


def test_subtracted_pairs_each_sample_done_with_the_iofq_of_its_can() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(4, role='sample', sample='water', can='1'),
        info(5, role='sample', sample='sds', can='1'),
        info(7, role='sample', sample='dmso', can='1'),
    ]
    rows = SUBTRACTED.rows(table(files, SUBTRACTED), iofq_read('1', '4', '5'))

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
    files = [info(1, role='background'), info(4, role='sample', **sample)]

    rows = SUBTRACTED.rows(table(files, SUBTRACTED), iofq_read(*done))

    assert rows.at['4', 'sample'] == 'r4.iofq'
    assert pd.isna(rows.at['4', 'background'])


def test_subtracted_reads_the_role_and_the_can_from_the_files_now() -> None:
    read = iofq_read('1', '2', '4')
    files = [info(1), info(2), info(4, role='sample', can='2')]

    assert (
        SUBTRACTED.rows(table(files, SUBTRACTED), read).at['4', 'background']
        == 'r2.iofq'
    )
    only_a_can = table([info(4, role='background')], SUBTRACTED)
    assert SUBTRACTED.rows(only_a_can, read).empty


def test_a_subtracted_result_is_described_by_the_runs_of_the_sample_and_the_can(
    tmp_path: Path,
) -> None:
    files = [info(1, role='background'), info(4, role='sample', can='1')]
    rows = SUBTRACTED.rows(table(files, SUBTRACTED), iofq_read('1', '4'))
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        manager = BatchManager(client, definitions=FolderDefinitions(tmp_path))
        batch = manager.create(SUBTRACT.name, title='Subtracted', table=rows)
        writing = Writing(
            manager, LOKI.writers, description_templates=LOKI.description_templates
        )

        _, metadata = writing.by_options(batch.label)

    assert metadata['4'].description == 'Sample 4, can subtracted 1'


def test_measured_runs_fill_iofq_whose_iofq_subtracted_reads_to_fill_subtract() -> None:
    assert can_fill(MEASURED_RUNS, IOFQ)
    assert can_fill(SUBTRACTED, SUBTRACT)
    assert outputs_read(SUBTRACTED, IOFQ) == {'iofq': 'iofq'}
    assert not can_read(SUBTRACTED, SUBTRACT)


def test_the_source_gives_its_columns_without_files(tmp_path: Path) -> None:
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        batch = Batch(client, IOFQ, label='iofq', table=rows_of(client, MEASURED_RUNS))

    assert batch.parameter_columns == ('run', 'transmission')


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
    # Run 1 is the transmission run of each row: the role of a raw file only
    # narrows what pairs and what a form offers.
    iofq = frames.reduce_table(
        client,
        Template(IOFQ, params=settings),
        rows_of(client, MEASURED_RUNS).assign(transmission='run:1'),
        label='iofq',
        staged=True,
    )
    read = read_of(iofq, outputs_read(SUBTRACTED, IOFQ))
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
