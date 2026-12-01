# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""LoKI's pairing on plain data, and its batch on the coda file."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import Batch, FileInfo, left_to_reduce, ready, rows_of
from ess.batch.table import dtypes
from ess.instruments.loki.batch import (
    CAN_RUNS,
    MEASURED_RUNS,
    SAMPLE_RUNS,
    SUBTRACTED,
    pair_by_sample,
)
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.specs import (
    CALIBRATED_DETECTOR,
    IOFQ,
    MASKS,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, file, local
from ess.spec import FileRef


def info(run: int, **metadata: object) -> FileInfo:
    return FileInfo(FileRef(file=f'uuid:{run}'), {'run': run, **metadata})


def test_a_column_of_iofq_has_the_dtype_of_its_parameter() -> None:
    assert dtypes(IofQParams) == {
        'run': 'string',
        'transmission': 'string',
        'empty_beam': 'string',
        'direct_beam': 'string',
        'masks': 'string',
        'beam_centre': 'object',
        'wavelength': 'object',
        'q': 'object',
        'corrections': 'object',
        'banks': 'object',
        'background': 'string',
    }


def test_a_sample_run_pairs_with_the_last_transmission_run_of_its_sample() -> None:
    rows = pair_by_sample(
        [
            info(1, role='sample', sample='water'),
            info(2, role='transmission', sample='water'),
            info(3, role='transmission', sample='water'),
            info(4, role='transmission', sample='sds'),
        ]
    )

    assert rows.to_dict('index') == {
        '1': {'name': 'water', 'run': 'uuid:1', 'transmission': 'uuid:3'}
    }


def test_a_can_run_pairs_with_the_last_transmission_run_of_its_can() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(2, role='transmission', sample='can'),
        info(3, role='sample', sample='water'),
        info(4, role='transmission', sample='water'),
        info(5, role='transmission', sample='can'),
    ]

    assert CAN_RUNS.rows(files).to_dict('index') == {
        '1': {'name': 'can', 'run': 'uuid:1', 'transmission': 'uuid:5'}
    }
    assert list(SAMPLE_RUNS.rows(files).index) == ['3']


def test_measured_runs_are_samples_and_cans_with_their_role() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(2, role='transmission', sample='can'),
        info(3, role='sample', sample='water'),
        info(4, role='transmission', sample='water'),
        info(5, role='transmission'),
    ]

    assert MEASURED_RUNS.rows(files).to_dict('index') == {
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

    rows = pair_by_sample(files)

    pd.testing.assert_frame_equal(rows, pair_by_sample(files[::-1]))
    assert rows['transmission'].to_dict() == {'2': 'uuid:11', '10': 'uuid:11'}


def test_a_row_is_keyed_by_its_run_or_by_its_file_without_one() -> None:
    rows = pair_by_sample(
        [
            info(342, role='sample', sample='water'),
            FileInfo(FileRef(file='uuid:x'), {'role': 'sample', 'sample': 'oil'}),
        ]
    )

    assert list(rows.index) == ['342', 'uuid:x']


def test_a_sample_measured_twice_has_two_rows() -> None:
    rows = pair_by_sample(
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
    files: list[FileInfo],
) -> None:
    assert pd.isna(pair_by_sample(files).at['1', 'transmission'])


def test_other_runs_make_no_row() -> None:
    assert pair_by_sample([info(1, role='background'), info(2)]).empty


def iofq_results(**status: str) -> pd.DataFrame:
    """A result table of a batch of I(Q): a row per key, its record ``r<key>``."""
    keys = list(status)
    return pd.DataFrame(
        {'status': list(status.values()), 'record': [f'r{k}' for k in keys]},
        index=pd.Index(keys, name='key'),
    )


def test_subtracted_pairs_each_sample_done_with_the_iofq_of_its_can() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(4, role='sample', sample='water', can='1'),
        info(5, role='sample', sample='sds', can='1'),
        info(7, role='sample', sample='dmso', can='1'),
    ]
    read = iofq_results(**{'1': 'done', '4': 'done', '5': 'done', '7': 'running'})

    rows = SUBTRACTED.rows(files, read)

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
    ('can', 'status'),
    [(None, 'done'), ('1', 'failed'), ('1', 'running'), ('2', 'done')],
    ids=['no can', 'can failed', 'can running', 'can not in the batch read'],
)
def test_subtracted_leaves_the_background_empty_until_the_can_is_done(
    can: str | None, status: str
) -> None:
    sample = {} if can is None else {'can': can}
    files = [info(1, role='background'), info(4, role='sample', **sample)]

    rows = SUBTRACTED.rows(files, iofq_results(**{'1': status, '4': 'done'}))

    assert rows.at['4', 'sample'] == 'r4.iofq'
    assert pd.isna(rows.at['4', 'background'])


def test_subtracted_reads_the_role_and_the_can_from_the_files_now() -> None:
    read = iofq_results(**{'1': 'done', '2': 'done', '4': 'done'})
    files = [info(1), info(2), info(4, role='sample', can='2')]

    assert SUBTRACTED.rows(files, read).at['4', 'background'] == 'r2.iofq'
    assert SUBTRACTED.rows([info(4, role='background')], read).empty


def test_the_source_gives_its_columns_without_files(tmp_path: Path) -> None:
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        batch = Batch(client, IOFQ, label='iofq', table=rows_of(client, SAMPLE_RUNS))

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
    mask_file: Path,
    direct_beam: Path,
) -> Iterator[Client]:
    """Two sample runs, 1 and 4, and two cans, 2 and 3, with no transmission run."""
    table = [
        {'file': str(coda_file), 'run': 1, 'role': 'sample', 'sample': 'water'},
        {'file': str(can_file), 'run': 2, 'role': 'background', 'sample': 'can A'},
        {'file': str(beam_file), 'run': 3, 'role': 'background', 'sample': 'can B'},
        {'file': str(oil_file), 'run': 4, 'role': 'sample', 'sample': 'oil'},
        {'file': str(mask_file), 'kind': 'mask'},
        {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
    ]
    with local(
        proposal='p1', files=FolderFiles(coda_file.parent, table), bind=BINDINGS
    ) as client:
        yield client


def test_sample_runs_subtract_the_cans_of_a_batch_that_their_cells_refer_to(
    client: Client, mask_file: Path, direct_beam: Path, beam_centre: BeamCentre
) -> None:
    detector = client.submit(CALIBRATED_DETECTOR, params={'run': file(run=1)})
    masks = client.submit(
        MASKS,
        params={
            'detector': detector.ref('detector'),
            'mask_files': [file(path=mask_file)],
        },
    )
    settings = {
        'empty_beam': file(run=1),
        'direct_beam': file(path=direct_beam),
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
        'masks': masks.ref('masks'),
        'beam_centre': beam_centre.model_dump(),
        'banks': ['loki_detector_0', 'loki_detector_1'],
    }
    # Run 1 is the transmission run of each row: the role of a raw file only
    # narrows what pairs and what a form offers.
    cans = Batch(
        client,
        IOFQ,
        label='cans',
        table=rows_of(client, CAN_RUNS).assign(transmission='run:1'),
        settings=settings | {'background': None},
        staged=True,
    )
    can = cans.reduce(ready(cans.state()))
    # The background is a column: each row of a staged batch may have its own.
    background = {'1': str(can['2'].ref('iofq')), '4': str(can['3'].ref('iofq'))}
    table = rows_of(client, SAMPLE_RUNS).assign(
        transmission='run:1', background=pd.Series(background)
    )
    samples = Batch(
        client, IOFQ, label='samples', table=table, settings=settings, staged=True
    )
    assert ready(samples.state()) == ['1', '4']

    records = samples.reduce(ready(samples.state()))

    assert client.wait(records) == {'1': 'completed', '4': 'completed'}
    iofq = {key: client.output(record, 'iofq') for key, record in records.items()}
    assert iofq['1'].intensity.sizes == {'Q': 100}
    assert {key: q.background_run for key, q in iofq.items()} == {'1': '2', '4': '3'}
    assert left_to_reduce(samples.state()) == []
    samples.close()
    cans.close()
