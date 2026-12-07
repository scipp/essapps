# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The specs through a client of an in-process workspace, over a folder of files and
a table a person fills.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
import scipp as sc
from ess.instruments.loki.bindings import BINDINGS, iofq_binding
from ess.instruments.loki.specs import (
    BEAM_CENTRE,
    CALIBRATED_DETECTOR,
    CREATE_MASK,
    IOFQ,
    MASKS,
    SUBTRACT,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, Record, SubmitError, Template, file, local

from .conftest import BEAM

ONE_BANK = ['loki_detector_0']


@pytest.fixture
def client(files: FolderFiles) -> Iterator[Client]:
    with local(proposal='p1', files=files, bind=BINDINGS) as client:
        yield client


@pytest.fixture
def detector(client: Client) -> Record:
    return client.submit(CALIBRATED_DETECTOR, params={'run': file(run=1)})


@pytest.fixture
def masks(client: Client, detector: Record, mask_file: Path) -> Record:
    return client.submit(
        MASKS,
        params={
            'detector': detector.ref('detector'),
            'mask_files': [file(path=mask_file)],
        },
    )


@pytest.fixture
def iofq_settings(direct_beam: Path, beam_centre: BeamCentre) -> dict[str, object]:
    return {
        'empty_beam': file(run=1),
        'direct_beam': file(path=direct_beam),
        'beam_centre': beam_centre.model_dump(),
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
        'banks': ONE_BANK,
    }


def test_masks_then_iofq_is_iofq_of_the_values_referenced(
    client: Client,
    masks: Record,
    iofq_settings: dict[str, object],
    iofq_values: dict[str, object],
    direct_beam: Path,
) -> None:
    runs = {'run': file(run=1), 'transmission': file(run=1)}
    params = {**iofq_settings, **runs, 'masks': masks.ref('masks')}
    iofq = client.compute(IOFQ, params=params)

    plain = iofq_binding.compute(
        IofQParams(
            **iofq_values,
            masks=client.output(masks, 'masks'),
            direct_beam=direct_beam,
            banks=ONE_BANK,
        )
    )
    assert sc.identical(
        client.output(iofq, 'iofq').intensity, plain.iofq.intensity, equal_nan=True
    )


def test_a_beam_centre_that_is_not_finite_fails_its_record_with_the_reason(
    client: Client, detector: Record, masks: Record
) -> None:
    # The counts of the coda file are noise, and show no beam.
    centre = client.submit(
        BEAM_CENTRE,
        params={'detector': detector.ref('detector'), 'masks': masks.ref('masks')},
    )
    client.wait(centre)
    assert 'loki_detector_0 is not finite' in str(client.failure(centre))


def test_a_beam_centre_found_is_referenced_by_a_mask_and_by_iofq(
    client: Client, mask_file: Path, iofq_settings: dict[str, object]
) -> None:
    # Run 3 counts a beam on the rear bank.
    image = client.submit(CALIBRATED_DETECTOR, params={'run': file(run=3)}).ref(
        'detector'
    )
    masks = client.submit(
        MASKS, params={'detector': image, 'mask_files': [file(path=mask_file)]}
    )
    centre = client.submit(
        BEAM_CENTRE, params={'detector': image, 'masks': masks.ref('masks')}
    )
    angles = {
        'detector': image,
        'base': masks.ref('masks'),
        'shapes': [{'start': 0.0, 'stop': 0.2}],
    }
    referenced = client.submit(
        CREATE_MASK, params={**angles, 'beam_centre': centre.ref('centre')}
    )
    iofq = {
        **iofq_settings,
        'run': file(run=1),
        'transmission': file(run=1),
        'masks': referenced.ref('masks'),
    }
    with_reference = client.compute(
        IOFQ, params={**iofq, 'beam_centre': centre.ref('centre')}
    )
    found = client.output(centre, 'centre')
    typed = client.compute(
        CREATE_MASK, params={**angles, 'beam_centre': found.model_dump()}
    )
    with_typed = client.compute(
        IOFQ, params={**iofq, 'beam_centre': found.model_dump()}
    )

    assert (found.x, found.y) == pytest.approx(BEAM, abs=3e-3)
    mask, typed_mask = (
        client.output(record, 'masks').masks['loki_detector_0']['angle ranges']
        for record in (referenced, typed)
    )
    assert mask.values.any()
    assert sc.identical(mask, typed_mask)
    assert sc.identical(
        client.output(with_reference, 'iofq').intensity,
        client.output(with_typed, 'iofq').intensity,
        equal_nan=True,
    )


def test_an_angle_mask_changes_iofq(
    client: Client,
    detector: Record,
    masks: Record,
    iofq_settings: dict[str, object],
) -> None:
    angles = client.submit(
        CREATE_MASK,
        params={
            'detector': detector.ref('detector'),
            'beam_centre': iofq_settings['beam_centre'],
            'base': masks.ref('masks'),
            'shapes': [{'start': 3.0, 'stop': 180.0}],
        },
    )
    runs = {'run': file(run=1), 'transmission': file(run=1)}
    settings = {**iofq_settings, **runs}
    without = client.compute(IOFQ, params={**settings, 'masks': masks.ref('masks')})
    with_angles = client.compute(
        IOFQ, params={**settings, 'masks': angles.ref('masks')}
    )
    first = client.output(without, 'iofq').intensity
    second = client.output(with_angles, 'iofq').intensity
    assert sc.identical(  # well inside the range kept
        first['Q', 0], second['Q', 0], equal_nan=True
    )
    assert not sc.identical(first, second, equal_nan=True)


def test_a_mask_around_a_typed_centre_needs_no_other_masks(
    client: Client, detector: Record
) -> None:
    angles = client.compute(
        CREATE_MASK,
        params={
            'detector': detector.ref('detector'),
            'beam_centre': {'x': 0.0, 'y': 0.0, 'z': 1.0},
            'base': None,
            'shapes': [{'start': 0.0, 'stop': 1.0}],
        },
    )
    assert client.failure(angles) is None


def test_a_mask_without_ranges_is_refused_at_submit(
    client: Client, detector: Record
) -> None:
    with pytest.raises(SubmitError, match='shapes'):
        client.submit(
            CREATE_MASK,
            params={
                'detector': detector.ref('detector'),
                'beam_centre': {'x': 0.0, 'y': 0.0, 'z': 1.0},
                'base': None,
                'shapes': [],
            },
        )


def test_subtract_reads_the_iofq_of_each_sample_of_a_stage_and_of_the_can(
    client: Client, masks: Record, iofq_settings: dict[str, object]
) -> None:
    settings = {**iofq_settings, 'masks': masks.ref('masks')}
    can = client.submit(
        IOFQ, params={**settings, 'run': file(run=2), 'transmission': file(run=2)}
    )
    stage = client.stage(
        Template(IOFQ, params=settings, blanks=('run', 'transmission'))
    )
    runs = {run: {'run': file(run=run), 'transmission': file(run=1)} for run in (1, 3)}
    samples = {run: client.submit(stage, params=params) for run, params in runs.items()}
    subtracted = {
        run: client.submit(
            SUBTRACT,
            params={'sample': sample.ref('iofq'), 'background': can.ref('iofq')},
        )
        for run, sample in samples.items()
    }
    client.wait(list(subtracted.values()))

    can_iofq = client.output(can, 'iofq').intensity
    for run, record in subtracted.items():
        result = client.output(record, 'iofq')
        alone = client.compute(IOFQ, params={**settings, **runs[run]})
        assert result.background_run == '2'
        assert sc.identical(
            result.intensity,
            client.output(alone, 'iofq').intensity - can_iofq,
            equal_nan=True,
        )


@pytest.mark.parametrize('param', ['sample', 'background'])
def test_a_subtracted_iofq_is_refused_at_submit_as_sample_or_can_of_a_subtraction(
    client: Client, masks: Record, iofq_settings: dict[str, object], param: str
) -> None:
    runs = {'run': file(run=1), 'transmission': file(run=1)}
    iofq = client.submit(
        IOFQ, params={**iofq_settings, **runs, 'masks': masks.ref('masks')}
    ).ref('iofq')
    subtracted = client.submit(SUBTRACT, params={'sample': iofq, 'background': iofq})
    with pytest.raises(
        SubmitError, match=rf'{param}: .* of type SubtractedIofQ, does not fit IofQ'
    ):
        client.submit(
            SUBTRACT,
            params={'sample': iofq, 'background': iofq, param: subtracted.ref('iofq')},
        )


def test_a_file_of_another_kind_is_refused(
    client: Client, masks: Record, mask_file: Path, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match='does not fit the field'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(path=mask_file),
                'transmission': file(run=1),
                'masks': masks.ref('masks'),
            },
        )


def test_a_typed_beam_centre_without_a_distance_is_refused_at_submit(
    client: Client, masks: Record, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match='beam_centre'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(run=1),
                'transmission': file(run=1),
                'masks': masks.ref('masks'),
                'beam_centre': {'x': 0.01, 'y': 0.01, 'z': 0.0},
            },
        )


def test_a_bank_given_twice_is_refused_at_submit(
    client: Client, masks: Record, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match=r'banks: .*loki_detector_1 given more than'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(run=1),
                'transmission': file(run=1),
                'masks': masks.ref('masks'),
                'banks': ['loki_detector_1', 'loki_detector_0', 'loki_detector_1'],
            },
        )
