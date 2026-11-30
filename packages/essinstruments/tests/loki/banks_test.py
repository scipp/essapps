# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
from pathlib import Path

import numpy as np
import pytest
import sciline
import scipp as sc
import scipp.testing
from ess import loki
from ess.instruments.loki.banks import iofq_over_banks
from ess.loki import data
from ess.sans.types import (
    BackgroundRun,
    BackgroundSubtractedIofQ,
    BeamCenter,
    CorrectForGravity,
    Denominator,
    DetectorMasks,
    DetectorPositionOffset,
    DirectBeam,
    EmptyBeamRun,
    Filename,
    IntensityQ,
    NeXusDetectorName,
    Numerator,
    QBins,
    ReducedQ,
    ReturnEvents,
    SampleRun,
    TransmissionRun,
    UncertaintyBroadcastMode,
    WavelengthBins,
)

BANKS = ('loki_detector_0', 'loki_detector_1')
WAVELENGTH = sc.linspace('wavelength', start=3.0, stop=10.0, num=36, unit='angstrom')
OUTPUTS = (IntensityQ[SampleRun], IntensityQ[BackgroundRun], BackgroundSubtractedIofQ)
# Values are float32; the references sum over banks in another order.
RTOL = sc.scalar(1e-5)


def make_workflow(
    file: Path, *, background: bool = True, return_events: bool = False
) -> sciline.Pipeline:
    """LoKI's workflow on one file for every run.

    The detector of the background run is shifted, so that the background differs
    from the sample. The monitors of the file count nothing outside 3-10 Å.
    """
    workflow = loki.LokiWorkflow()
    runs = [SampleRun, TransmissionRun[SampleRun], EmptyBeamRun]
    if background:
        runs += [BackgroundRun, TransmissionRun[BackgroundRun]]
        workflow[DetectorPositionOffset[BackgroundRun]] = sc.vector(
            [0.01, 0.0, 0.0], unit='m'
        )
    for run in runs:
        workflow[Filename[run]] = str(file)
    workflow[WavelengthBins] = WAVELENGTH
    workflow[QBins] = sc.linspace('Q', start=0.01, stop=0.3, num=101, unit='1/angstrom')
    workflow[CorrectForGravity] = True
    workflow[UncertaintyBroadcastMode] = UncertaintyBroadcastMode.upper_bound
    workflow[ReturnEvents] = return_events
    workflow[DirectBeam] = None
    workflow[DetectorMasks] = {}
    workflow[BeamCenter] = sc.vector([0.0, 0.0, 0.0], unit='m')
    return workflow


def assert_close(
    actual: sc.DataArray, expected: sc.DataArray, *, scale: float = 0.0
) -> None:
    """Equal up to ``RTOL`` relative to each value, or relative to ``scale``."""
    atol = RTOL.value * scale * sc.scalar(1.0, unit=expected.unit)
    sc.testing.assert_allclose(actual, expected, rtol=RTOL, atol=atol, equal_nan=True)


def assert_has_finite_non_zero_values(da: sc.DataArray) -> None:
    assert (np.isfinite(da.values) & (da.values != 0)).any()


@pytest.fixture(scope='session')
def coda_file() -> Path:
    return Path(data.loki_coda_file())


@pytest.fixture(scope='session')
def workflow(coda_file: Path) -> sciline.Pipeline:
    return make_workflow(coda_file)


@pytest.fixture(scope='session')
def plain(workflow: sciline.Pipeline) -> dict[str, dict]:
    """Per bank, values from the workflow with ``NeXusDetectorName`` set."""
    keys = (
        *(
            ReducedQ[run, part]
            for run in (SampleRun, BackgroundRun)
            for part in (Numerator, Denominator)
        ),
        *OUTPUTS,
    )
    results = {}
    for bank in BANKS:
        bank_workflow = workflow.copy()
        bank_workflow[NeXusDetectorName] = bank
        results[bank] = bank_workflow.compute(keys)
    return results


@pytest.fixture(scope='session')
def one_bank(workflow: sciline.Pipeline) -> dict:
    return iofq_over_banks(workflow, BANKS[:1], outputs=OUTPUTS)({})


@pytest.fixture(scope='session')
def two_banks(workflow: sciline.Pipeline) -> dict:
    return iofq_over_banks(workflow, BANKS, outputs=OUTPUTS)({})


def iofq_from_sums(
    plain: dict[str, dict], run: type, scale: dict[str, float] | None = None
) -> sc.DataArray:
    """Sum of the numerators over the sum of the denominators, each denominator
    multiplied by its bank's ``scale``."""
    scale = scale or {}
    numerator = sc.reduce(
        [plain[bank][ReducedQ[run, Numerator]].hist() for bank in BANKS]
    ).sum()
    denominator = sc.reduce(
        [
            plain[bank][ReducedQ[run, Denominator]] * scale.get(bank, 1.0)
            for bank in BANKS
        ]
    ).sum()
    return numerator / denominator


def test_one_bank_gives_what_the_workflow_of_that_bank_gives(
    one_bank: dict, plain: dict[str, dict]
) -> None:
    for key in OUTPUTS:
        assert sc.identical(one_bank[key], plain[BANKS[0]][key], equal_nan=True)
    assert_has_finite_non_zero_values(one_bank[BackgroundSubtractedIofQ])


def test_several_banks_give_the_sum_of_numerators_over_the_sum_of_denominators(
    two_banks: dict, plain: dict[str, dict]
) -> None:
    sample = iofq_from_sums(plain, SampleRun)
    background = iofq_from_sums(plain, BackgroundRun)
    # The reference adds the variance of the monitor term once per bank.
    assert_close(sc.values(two_banks[IntensityQ[SampleRun]]), sc.values(sample))
    assert_close(sc.values(two_banks[IntensityQ[BackgroundRun]]), sc.values(background))
    # A difference of nearly equal intensities: rounding is relative to them.
    assert_close(
        sc.values(two_banks[BackgroundSubtractedIofQ]),
        sc.values(sample - background),
        scale=sc.nanmax(abs(sample.data)).value,
    )
    assert_has_finite_non_zero_values(two_banks[BackgroundSubtractedIofQ])


def test_a_value_given_per_call_gives_what_the_workflow_value_gives(
    workflow: sciline.Pipeline, coda_file: Path, one_bank: dict
) -> None:
    run = iofq_over_banks(
        workflow, BANKS[:1], inputs=(Filename[SampleRun],), outputs=OUTPUTS
    )
    for _ in range(2):
        result = run({Filename[SampleRun]: str(coda_file)})
        for key in OUTPUTS:
            assert sc.identical(result[key], one_bank[key], equal_nan=True)


def test_each_bank_uses_its_own_direct_beam(
    workflow: sciline.Pipeline, plain: dict[str, dict]
) -> None:
    scale = {BANKS[0]: 2.0, BANKS[1]: 5.0}
    per_bank = {
        bank: {
            DirectBeam: sc.DataArray(
                sc.full(sizes={'wavelength': WAVELENGTH.size - 1}, value=factor),
                coords={'wavelength': WAVELENGTH},
            )
        }
        for bank, factor in scale.items()
    }

    result = iofq_over_banks(
        workflow, BANKS, per_bank=per_bank, outputs=(IntensityQ[SampleRun],)
    )({})

    assert_close(
        sc.values(result[IntensityQ[SampleRun]]),
        sc.values(iofq_from_sums(plain, SampleRun, scale)),
    )


def test_return_events_gives_events_whose_histogram_is_the_result_without_them(
    coda_file: Path, two_banks: dict
) -> None:
    workflow = make_workflow(coda_file, return_events=True)
    runs = (IntensityQ[SampleRun], IntensityQ[BackgroundRun])

    result = iofq_over_banks(workflow, BANKS, outputs=runs)({})

    for key in runs:
        assert result[key].is_binned
        assert_close(result[key].hist(), two_banks[key])


def test_outputs_of_the_sample_run_need_no_background_run(
    coda_file: Path, one_bank: dict
) -> None:
    workflow = make_workflow(coda_file, background=False)

    result = iofq_over_banks(workflow, BANKS[:1], outputs=(IntensityQ[SampleRun],))({})

    assert sc.identical(
        result[IntensityQ[SampleRun]], one_bank[IntensityQ[SampleRun]], equal_nan=True
    )


@pytest.mark.parametrize('banks', [(), ('loki_detector_0', 'loki_detector_0')])
def test_banks_that_are_empty_or_repeated_raise(banks: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match='banks'):
        iofq_over_banks(loki.LokiWorkflow(), banks)


def test_per_bank_for_a_bank_not_in_banks_raises() -> None:
    with pytest.raises(ValueError, match='loki_detector_1'):
        iofq_over_banks(
            loki.LokiWorkflow(),
            ['loki_detector_0'],
            per_bank={'loki_detector_1': {DirectBeam: None}},
        )
