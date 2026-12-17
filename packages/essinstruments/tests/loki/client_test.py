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
    COMBINED_IOFQ,
    IOFQ,
    SUBTRACT,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, SubmitError, Template, file, local

from .conftest import BEAM

ONE_BANK = ['loki_detector_0']


@pytest.fixture
def client(files: FolderFiles) -> Iterator[Client]:
    with local(proposal='p1', files=files, bind=BINDINGS) as client:
        yield client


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


def test_iofq_is_iofq_of_the_values_given(
    client: Client,
    iofq_settings: dict[str, object],
    iofq_values: dict[str, object],
    direct_beam: Path,
) -> None:
    runs = {'run': file(run=1), 'transmission': file(run=1)}
    iofq = client.compute(IOFQ, params={**iofq_settings, **runs})

    plain = iofq_binding.compute(
        IofQParams(**iofq_values, direct_beam=direct_beam, banks=ONE_BANK)
    )
    assert sc.identical(
        client.output(iofq, 'iofq').intensity, plain.iofq.intensity, equal_nan=True
    )


def test_a_beam_centre_that_is_not_finite_fails_its_record_with_the_reason(
    client: Client,
) -> None:
    # The counts of the coda file are noise, and show no beam.
    centre = client.submit(BEAM_CENTRE, params={'run': file(run=1)})
    client.wait(centre)
    assert 'loki_detector_0 is not finite' in str(client.failure(centre))


def test_a_beam_centre_found_is_referenced_by_iofq(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    # Run 3 counts a beam on the rear bank.
    centre = client.submit(BEAM_CENTRE, params={'run': file(run=3)})
    iofq = {**iofq_settings, 'run': file(run=1), 'transmission': file(run=1)}
    with_reference = client.compute(
        IOFQ, params={**iofq, 'beam_centre': centre.ref('centre')}
    )
    found = client.output(centre, 'centre')
    with_typed = client.compute(
        IOFQ, params={**iofq, 'beam_centre': found.model_dump()}
    )

    assert (found.x, found.y) == pytest.approx(BEAM, abs=3e-3)
    assert sc.identical(
        client.output(with_reference, 'iofq').intensity,
        client.output(with_typed, 'iofq').intensity,
        equal_nan=True,
    )


def test_subtract_reads_the_iofq_of_each_sample_of_a_stage_and_of_the_can(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    can = client.submit(
        IOFQ, params={**iofq_settings, 'run': file(run=2), 'transmission': file(run=2)}
    )
    stage = client.stage(
        Template(IOFQ, params=iofq_settings, blanks=('run', 'transmission'))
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
        alone = client.compute(IOFQ, params={**iofq_settings, **runs[run]})
        assert result.background_run == '2'
        assert sc.identical(
            result.intensity,
            client.output(alone, 'iofq').intensity - can_iofq,
            equal_nan=True,
        )


def test_subtract_reads_a_combined_iofq_as_the_sample(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    can = client.submit(
        IOFQ, params={**iofq_settings, 'run': file(run=2), 'transmission': file(run=2)}
    )
    sample = client.submit(
        COMBINED_IOFQ,
        params={
            **iofq_settings,
            'run': [file(run=4), file(run=5)],
            'transmission': file(run=1),
        },
    )
    subtracted = client.compute(
        SUBTRACT, params={'sample': sample.ref('iofq'), 'background': can.ref('iofq')}
    )

    result = client.output(subtracted, 'iofq')
    assert (result.run, result.background_run) == ('4, 5', '2')
    assert sc.identical(
        result.intensity,
        client.output(sample, 'iofq').intensity - client.output(can, 'iofq').intensity,
        equal_nan=True,
    )


def test_runs_that_cannot_be_merged_fail_the_record_with_the_reason(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    # The can file is a copy of the coda file, so the runs overlap in time.
    combined = client.submit(
        COMBINED_IOFQ,
        params={
            **iofq_settings,
            'run': [file(run=1), file(run=2)],
            'transmission': file(run=1),
        },
    )
    client.wait(combined)
    assert 'cannot merge' in str(client.failure(combined))
    assert 'starts before the end of' in str(client.failure(combined))


def test_a_run_given_twice_to_combined_iofq_is_refused_at_submit(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match=r'run: .* given more than once'):
        client.submit(
            COMBINED_IOFQ,
            params={
                **iofq_settings,
                'run': [file(run=4), file(run=5), file(run=4)],
                'transmission': file(run=1),
            },
        )


@pytest.mark.parametrize('param', ['sample', 'background'])
def test_a_subtracted_iofq_is_refused_at_submit_as_sample_or_can_of_a_subtraction(
    client: Client, iofq_settings: dict[str, object], param: str
) -> None:
    runs = {'run': file(run=1), 'transmission': file(run=1)}
    iofq = client.submit(IOFQ, params={**iofq_settings, **runs}).ref('iofq')
    subtracted = client.submit(SUBTRACT, params={'sample': iofq, 'background': iofq})
    with pytest.raises(
        SubmitError, match=rf'{param}: .* of type SubtractedIofQ, does not fit IofQ'
    ):
        client.submit(
            SUBTRACT,
            params={'sample': iofq, 'background': iofq, param: subtracted.ref('iofq')},
        )


def test_a_file_of_another_kind_is_refused(
    client: Client, mask_file: Path, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match='does not fit the field'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(path=mask_file),
                'transmission': file(run=1),
            },
        )


def test_a_typed_beam_centre_without_a_distance_is_refused_at_submit(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match='beam_centre'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(run=1),
                'transmission': file(run=1),
                'beam_centre': {'x': 0.01, 'y': 0.01, 'z': 0.0},
            },
        )


def test_a_bank_given_twice_is_refused_at_submit(
    client: Client, iofq_settings: dict[str, object]
) -> None:
    with pytest.raises(SubmitError, match=r'banks: .*loki_detector_1 given more than'):
        client.submit(
            IOFQ,
            params={
                **iofq_settings,
                'run': file(run=1),
                'transmission': file(run=1),
                'banks': ['loki_detector_1', 'loki_detector_0', 'loki_detector_1'],
            },
        )
