# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""LoKI's pairing on plain data, and its batch on the coda file."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import Batch, FileInfo, left_to_reduce, ready, rows_of
from ess.batch.table import dtypes
from ess.instruments.loki.batch import SAMPLE_RUNS, pair_by_sample
from ess.instruments.loki.bindings import BINDINGS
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


def test_the_source_gives_its_columns_without_files(tmp_path: Path) -> None:
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        batch = Batch(client, IOFQ, label='iofq', table=rows_of(client, SAMPLE_RUNS))

    assert batch.parameter_columns == ('run', 'transmission')


@pytest.fixture
def client(
    coda_file: Path, can_file: Path, mask_file: Path, direct_beam: Path
) -> Iterator[Client]:
    # The can file is also the transmission run of the sample: the role of a raw
    # file only narrows what pairs and what a form offers.
    table = [
        {'file': str(coda_file), 'run': 1, 'role': 'sample', 'sample': 'water'},
        {'file': str(can_file), 'run': 2, 'role': 'transmission', 'sample': 'water'},
        {'file': str(mask_file), 'kind': 'mask'},
        {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
    ]
    with local(
        proposal='p1', files=FolderFiles(coda_file.parent, table), bind=BINDINGS
    ) as client:
        yield client


def test_a_batch_of_iofq_over_real_workflows(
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
    can = client.submit(
        IOFQ,
        params={
            **settings,
            'run': file(run=2),
            'transmission': file(run=2),
            'background': None,
        },
    )
    # The background is a column: each row of a staged batch may have its own.
    table = rows_of(client, SAMPLE_RUNS).assign(background=str(can.ref('iofq')))
    batch = Batch(
        client, IOFQ, label='iofq', table=table, settings=settings, staged=True
    )
    assert ready(batch.state()) == ['1']

    records = batch.reduce(ready(batch.state()))

    assert client.wait(records) == {'1': 'completed'}
    iofq = client.output(records['1'], 'iofq')
    assert iofq.intensity.sizes == {'Q': 100}
    assert iofq.background_run == client.output(can, 'iofq').run
    assert left_to_reduce(batch.state()) == []
    batch.close()
