# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The bindings on a raw file of LoKI with nine banks, against plain esssans.
"""

import re
import shutil
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest
import sciline
import scipp as sc
from ess.instruments.loki import bindings
from ess.instruments.loki.banks import iofq_over_banks
from ess.instruments.loki.specs import (
    BANKS,
    BEAM_CENTRE_BANK,
    BeamCentreOutputs,
    BeamCentreParams,
    CombinedIofQParams,
    IofQ,
    IofQOutputs,
    IofQParams,
    SubtractParams,
)
from ess.loki.workflow import DETECTOR_BANK_SIZES
from ess.reduce.nexus.merge import MergeError
from ess.sans.types import (
    BackgroundRun,
    BackgroundSubtractedIofQ,
    DirectBeam,
    IntensityQ,
    NeXusDetectorName,
    SampleRun,
    WavelengthBands,
)

from ess.spec.testing import check_caching

from .conftest import BEAM, esssans_workflow

TWO_BANKS = ['loki_detector_0', 'loki_detector_1']


def iofq(values: dict[str, Any], **params: Any) -> IofQOutputs:
    return bindings.iofq_binding.compute(IofQParams(**(values | params)))


def combined_iofq(
    values: dict[str, Any], runs: list[Path], **params: Any
) -> IofQOutputs:
    return bindings.combined_iofq_binding.compute(
        CombinedIofQParams(**(values | {'run': runs} | params))
    )


def assert_has_finite_non_zero_values(da: sc.DataArray) -> None:
    assert (np.isfinite(da.values) & (da.values != 0)).any()


@pytest.fixture(scope='session')
def one_bank(iofq_values: dict[str, Any]) -> IofQOutputs:
    return iofq(iofq_values, direct_beam=None, banks=['loki_detector_0'])


@pytest.fixture(scope='session')
def can(iofq_values: dict[str, Any], can_file: Path) -> IofQ:
    """The I(Q) of the can file over two banks, with its own transmission run."""
    values = iofq_values | {'run': can_file, 'transmission': can_file}
    return iofq(values, direct_beam=None, banks=TWO_BANKS).iofq


@pytest.fixture(scope='session')
def two_banks(iofq_values: dict[str, Any], direct_beam: Path) -> IofQOutputs:
    """The I(Q) of the coda file over two banks, with their direct beams."""
    return iofq(iofq_values, direct_beam=direct_beam, banks=TWO_BANKS)


@pytest.fixture(scope='session')
def banded(iofq_values: dict[str, Any], direct_beam: Path) -> IofQOutputs:
    """As :func:`two_banks`, in four wavelength bands as well."""
    return iofq(
        iofq_values,
        direct_beam=direct_beam,
        banks=TWO_BANKS,
        wavelength_bands=4,
    )


@pytest.fixture(scope='session')
def combined_halves(
    iofq_values: dict[str, Any], halves: list[Path], direct_beam: Path
) -> IofQOutputs:
    """The halves of the coda file combined, as :func:`two_banks`."""
    return combined_iofq(iofq_values, halves, direct_beam=direct_beam, banks=TWO_BANKS)


def test_the_bank_names_are_those_of_esssans() -> None:
    assert list(DETECTOR_BANK_SIZES) == list(BANKS)


@pytest.fixture(scope='session')
def beam_centre_outputs(beam_file: Path) -> BeamCentreOutputs:
    return bindings.beam_centre_binding.compute(BeamCentreParams(run=beam_file))


def test_the_beam_centre_is_the_centre_of_mass_of_the_rear_bank(
    beam_centre_outputs: BeamCentreOutputs,
) -> None:
    centre = beam_centre_outputs.centre
    assert (centre.x, centre.y) == pytest.approx(BEAM, abs=3e-3)
    assert centre.z > 0


def test_the_beam_centre_image_holds_the_counts_of_the_rear_bank_over_y_and_x(
    beam_centre_outputs: BeamCentreOutputs, beam_file: Path
) -> None:
    image = beam_centre_outputs.image
    assert image.sizes == {'y': 128, 'x': 128}
    with h5py.File(beam_file) as f:
        events = f[f'entry/instrument/{BEAM_CENTRE_BANK}/data/event_id'].size
    assert image.sum().value == events > 0


def test_a_beam_centre_from_counts_without_a_beam_is_refused(coda_file: Path) -> None:
    # The counts of the coda file are noise, so the finder's cutoff leaves no pixel.
    with pytest.raises(ValueError, match='loki_detector_0 is not finite'):
        bindings.beam_centre_binding.compute(BeamCentreParams(run=coda_file))


def test_iofq_is_that_of_the_sample_run_of_plain_esssans(
    one_bank: IofQOutputs, iofq_values: dict[str, Any]
) -> None:
    workflow = esssans_workflow(iofq_values)
    workflow[NeXusDetectorName] = 'loki_detector_0'
    expected = workflow.compute(IntensityQ[SampleRun])
    assert sc.identical(one_bank.iofq.intensity, expected, equal_nan=True)
    assert_has_finite_non_zero_values(one_bank.iofq.intensity)
    assert one_bank.iofq.title == 'loki'
    assert one_bank.iofq.run == '29868'
    assert one_bank.transmission_fraction.sizes == {'wavelength': 35}


def computation_differences(
    pipeline: sciline.Pipeline, key: Any, other: Any
) -> list[str]:
    """
    Where the computation of ``other`` differs from that of ``key`` in
    ``pipeline``: a key computed by another function, ``'X[Other] by f,
    X[Key] by g'``; or set to another value, ``'X[Other] = 2.0, X[Key] = 1.0'``.
    A key without a value and without a function is a value not set.

    The two graphs are walked together, argument by argument, so that each key
    of one is compared with the key in its place in the other.
    """
    first, second = (pipeline[k].to_networkx().nodes for k in (key, other))
    differences = []
    pairs, seen = [(key, other)], set()
    while pairs:
        if (pair := pairs.pop()) in seen:
            continue
        seen.add(pair)
        a, b = pair
        f, g = first[a].get('provider'), second[b].get('provider')
        if f is not None and g is not None and f.func is g.func:
            pairs.extend(zip(_inputs(f), _inputs(g), strict=True))
        elif f is not None or g is not None:
            differences.append(f'{_by(b, g)}, {_by(a, f)}')
        elif not _same(first[a].get('value', _UNSET), second[b].get('value', _UNSET)):
            differences.append(
                f'{_name(b)} = {second[b].get("value", "unset")}, '
                f'{_name(a)} = {first[a].get("value", "unset")}'
            )
    return sorted(differences)


_UNSET = object()


def _inputs(provider: sciline.Provider) -> list[Any]:
    """The keys that ``provider`` reads, in the order of its arguments."""
    return [*provider.arg_spec.args, *(k for _, k in provider.arg_spec.kwargs)]


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, sc.Variable | sc.DataArray | sc.Dataset | sc.DataGroup):
        return isinstance(b, type(a)) and sc.identical(a, b)
    return bool(a == b)


def _name(key: Any) -> str:
    """``key`` without the modules of its types: ``Filename[SampleRun]``."""
    return re.sub(r'[\w.]+\.(\w+)', r'\1', str(key))


def _by(key: Any, provider: sciline.Provider | None) -> str:
    if provider is None:
        return f'{_name(key)} as a value'
    return f'{_name(key)} by {provider.func.__qualname__}'


def test_the_iofq_binding_pipeline_computes_a_background_run_as_a_sample_run() -> None:
    # loki-iofq reduces every run, a sample or a can, as esssans' SampleRun.
    pipeline = bindings.iofq_binding.pipeline(
        {'banks': BANKS, 'direct_beam': None, 'wavelength_bands': None}
    )
    differences = computation_differences(
        pipeline, IntensityQ[SampleRun], IntensityQ[BackgroundRun]
    )
    assert not differences, (
        "loki-iofq reduces a can as esssans' SampleRun, but its pipeline computes "
        f'I(Q) of a BackgroundRun otherwise: {"; ".join(differences)}. So the role '
        'of a run changes its I(Q): make the role a parameter of loki-iofq, and set '
        'the run at the key of its role.'
    )


def test_subtract_of_iofq_and_a_can_is_that_of_one_workflow_of_plain_esssans(
    iofq_values: dict[str, Any],
    can_file: Path,
    can: IofQ,
) -> None:
    sample = iofq(iofq_values, direct_beam=None, banks=TWO_BANKS)
    outputs = bindings.subtract_binding.compute(
        SubtractParams(sample=sample.iofq, background=can)
    )

    workflow = esssans_workflow(iofq_values, can=can_file)
    expected = iofq_over_banks(workflow, TWO_BANKS)({})[BackgroundSubtractedIofQ]
    assert sc.identical(outputs.iofq.intensity, expected, equal_nan=True)
    assert_has_finite_non_zero_values(outputs.iofq.intensity)
    assert outputs.iofq.run == '29868'
    assert outputs.iofq.background_run == can.run == '2'


def toy_iofq(values: list[float], run: str) -> IofQ:
    """An I(Q) of 3 Q bins, with variances equal to the values."""
    intensity = sc.DataArray(
        sc.array(dims=['Q'], values=values, variances=values),
        coords={
            'Q': sc.linspace('Q', 0.0, 0.3, 4, unit='1/angstrom'),
            'wavelength': sc.array(dims=['wavelength'], values=[3.0, 10.0], unit='Å'),
        },
    )
    return IofQ(intensity=intensity, title=f'run {run}', run=run)


def test_subtract_gives_the_sample_minus_the_can_with_the_variances_added() -> None:
    outputs = bindings.subtract_binding.compute(
        SubtractParams(
            sample=toy_iofq([5.0, 6.0, 7.0], '1'),
            background=toy_iofq([1.0, 2.0, 3.0], '2'),
        )
    )

    assert sc.identical(
        outputs.iofq.intensity.data,
        sc.array(dims=['Q'], values=[4.0, 4.0, 4.0], variances=[6.0, 8.0, 10.0]),
    )
    assert (outputs.iofq.title, outputs.iofq.run) == ('run 1', '1')
    assert outputs.iofq.background_run == '2'


@pytest.mark.parametrize(
    ('coord', 'match'),
    [
        (
            'Q',
            r'the Q bins of the background, 3 bins from 0 to 0\.6 1/Å, differ '
            r'from those of the run, 3 bins from 0 to 0\.3 1/Å; reduce the '
            'background, run 2, with the same q',
        ),
        (
            'wavelength',
            r'the wavelength bins of the background, from 6 to 20 Å, differ from '
            r'those of the run, from 3 to 10 Å; reduce the background, run 2, with '
            'the same wavelength',
        ),
    ],
)
def test_subtract_refuses_a_can_of_other_q_bins_or_wavelength_range(
    coord: str, match: str
) -> None:
    can = toy_iofq([1.0, 2.0, 3.0], '2')
    da = can.intensity
    other = can.model_copy(
        update={'intensity': da.assign_coords({coord: da.coords[coord] * 2})}
    )
    with pytest.raises(ValueError, match=match):
        bindings.subtract_binding.compute(
            SubtractParams(sample=toy_iofq([5.0, 6.0, 7.0], '1'), background=other)
        )


def plain_iofq(
    workflow: sciline.Pipeline, direct_beam_curves: dict[str, sc.DataArray]
) -> sc.DataArray:
    """I(Q) of esssans' ``workflow`` over two banks, each with its direct beam."""

    def curve(bank: NeXusDetectorName) -> DirectBeam:
        return DirectBeam(direct_beam_curves[bank])

    workflow.insert(curve)
    key = IntensityQ[SampleRun]
    return iofq_over_banks(workflow, TWO_BANKS, outputs=(key,))({})[key]


def test_iofq_gives_each_bank_its_own_direct_beam(
    two_banks: IofQOutputs,
    iofq_values: dict[str, Any],
    direct_beam_curves: dict[str, sc.DataArray],
) -> None:
    expected = plain_iofq(esssans_workflow(iofq_values), direct_beam_curves)
    assert sc.identical(two_banks.iofq.intensity, expected, equal_nan=True)
    assert_has_finite_non_zero_values(two_banks.iofq.intensity)


def test_without_wavelength_bands_iofq_has_no_bands(two_banks: IofQOutputs) -> None:
    assert two_banks.iofq_bands is None


def test_wavelength_bands_leave_iofq_and_the_transmission_unchanged(
    two_banks: IofQOutputs, banded: IofQOutputs
) -> None:
    assert sc.identical(banded.iofq.intensity, two_banks.iofq.intensity, equal_nan=True)
    assert banded.iofq.title == two_banks.iofq.title
    assert banded.iofq.run == two_banks.iofq.run
    assert sc.identical(banded.transmission_fraction, two_banks.transmission_fraction)


def test_the_wavelength_bands_split_the_bins_into_bands_of_about_equal_length(
    banded: IofQOutputs,
) -> None:
    bands = banded.iofq_bands
    assert bands.sizes == {'band': 4, 'Q': 100}
    ranges = bands.coords['wavelength']
    assert ranges.dims == ('band', 'wavelength')
    assert ranges.unit == 'angstrom'
    # 35 bins of 0.2 angstrom, as 9, 9, 8 and 9 bins
    expected = [[3.0, 4.8], [4.8, 6.6], [6.6, 8.2], [8.2, 10.0]]
    assert np.allclose(ranges.values, expected)
    for band in range(4):
        assert_has_finite_non_zero_values(bands['band', band])


def test_the_wavelength_bands_are_the_iofq_of_esssans_in_those_bands(
    banded: IofQOutputs,
    iofq_values: dict[str, Any],
    direct_beam_curves: dict[str, sc.DataArray],
) -> None:
    workflow = esssans_workflow(iofq_values)
    workflow[WavelengthBands] = sc.array(
        dims=['wavelength'], values=[3.0, 4.8, 6.6, 8.2, 10.0], unit='angstrom'
    )
    expected = plain_iofq(workflow, direct_beam_curves)
    bands = banded.iofq_bands
    assert sc.identical(bands.data, expected.data, equal_nan=True)
    assert sc.identical(bands.coords['Q'], expected.coords['Q'])
    assert sc.identical(
        bands.coords['wavelength'],
        expected.coords['wavelength'].transpose(['band', 'wavelength']),
    )


@pytest.mark.parametrize(
    ('bands', 'match'),
    [
        (1, 'greater than or equal to 2'),
        (36, 'wavelength_bands is 36, more than the 35 wavelength bins'),
    ],
)
def test_iofq_refuses_fewer_than_two_or_more_wavelength_bands_than_bins(
    iofq_values: dict[str, Any], bands: int, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        iofq(
            iofq_values,
            direct_beam=None,
            banks=['loki_detector_0'],
            wavelength_bands=bands,
        )


def test_iofq_by_default_sums_all_nine_banks(iofq_values: dict[str, Any]) -> None:
    outputs = iofq(iofq_values, direct_beam=None)
    assert_has_finite_non_zero_values(outputs.iofq.intensity)


def iofq_stage_values(values: dict[str, Any], **params: Any) -> dict[str, Any]:
    """The values of I(Q) for a stage with the run blank."""
    return {k: v for k, v in values.items() if k != 'run'} | params


@pytest.mark.parametrize(
    ('banks', 'match'),
    [
        ([], 'banks is empty'),
        (['loki_detector_0', 'loki_detector_0'], r"duplicates: \['loki_detector_0'"),
        (['loki_detector_0', 'loki_detector_9'], r"no banks \['loki_detector_9'\]"),
    ],
)
def test_iofq_refuses_banks_that_are_unknown_empty_or_repeated(
    iofq_values: dict[str, Any],
    banks: list[str],
    match: str,
) -> None:
    fixed = iofq_stage_values(iofq_values, direct_beam=None, banks=banks)
    with pytest.raises(ValueError, match=match):
        bindings.iofq_binding.make_stage(fixed, ('run',))


def test_iofq_refuses_a_direct_beam_file_without_a_bank_of_the_request(
    iofq_values: dict[str, Any], direct_beam: Path
) -> None:
    fixed = iofq_stage_values(
        iofq_values,
        direct_beam=direct_beam,
        banks=['loki_detector_0', 'loki_detector_2'],
    )
    with pytest.raises(ValueError, match=r"banks \['loki_detector_2'\]"):
        bindings.iofq_binding.make_stage(fixed, ('run',))


def test_a_direct_beam_file_of_one_curve_is_refused(
    direct_beam_curves: dict[str, sc.DataArray], tmp_path: Path
) -> None:
    path = tmp_path / 'one-curve.h5'
    direct_beam_curves['loki_detector_0'].save_hdf5(path)
    with pytest.raises(ValueError, match='not a DataArray'):
        bindings.read_direct_beams(path)


@pytest.mark.parametrize(
    'curve',
    [
        sc.DataArray(sc.ones(sizes={'wavelength': 3}, unit='counts')),
        sc.DataArray(sc.ones(sizes={'tof': 3})),
        sc.ones(sizes={'wavelength': 3}),
    ],
)
def test_a_direct_beam_that_is_not_a_dimensionless_curve_in_wavelength_is_refused(
    direct_beam_curves: dict[str, sc.DataArray], curve: Any, tmp_path: Path
) -> None:
    path = tmp_path / 'direct-beam.h5'
    sc.DataGroup({**direct_beam_curves, 'loki_detector_1': curve}).save_hdf5(path)
    with pytest.raises(
        ValueError, match=r'direct-beam\.h5: the direct beam of loki_detector_1'
    ):
        bindings.read_direct_beams(path)


@pytest.mark.parametrize('bands', [None, 4])
def test_a_stage_with_the_run_blank_gives_the_plain_results(
    iofq_values: dict[str, Any],
    direct_beam: Path,
    coda_file: Path,
    can_file: Path,
    bands: int | None,
) -> None:
    fixed = iofq_stage_values(
        iofq_values,
        direct_beam=direct_beam,
        banks=TWO_BANKS,
        wavelength_bands=bands,
    )
    check_caching(
        bindings.iofq_binding,
        fixed,
        [{'run': s} for s in (coda_file, can_file, coda_file)],
        rtol=1e-5,
    )


def test_combined_iofq_of_one_run_is_the_iofq_of_that_run(
    one_bank: IofQOutputs, iofq_values: dict[str, Any], coda_file: Path
) -> None:
    combined = combined_iofq(
        iofq_values, [coda_file], direct_beam=None, banks=['loki_detector_0']
    )
    assert sc.identical(
        combined.iofq.intensity, one_bank.iofq.intensity, equal_nan=True
    )
    assert sc.identical(combined.transmission_fraction, one_bank.transmission_fraction)
    assert (combined.iofq.title, combined.iofq.run) == ('loki', '29868')


def test_the_halves_of_a_run_combined_give_the_iofq_of_the_whole_run(
    combined_halves: IofQOutputs, two_banks: IofQOutputs
) -> None:
    # The halves hold the events of the whole run, in another order. Counts of
    # weight 1 add up exactly in any order, so values and variances are identical.
    assert sc.identical(
        combined_halves.iofq.intensity, two_banks.iofq.intensity, equal_nan=True
    )
    assert sc.identical(
        combined_halves.transmission_fraction, two_banks.transmission_fraction
    )


def test_combined_iofq_states_every_run_and_the_title_of_the_first(
    combined_halves: IofQOutputs,
) -> None:
    assert combined_halves.iofq.run == '4, 5'
    assert combined_halves.iofq.title == 'loki'


def test_a_stage_with_the_runs_blank_gives_the_plain_results(
    iofq_values: dict[str, Any],
    halves: list[Path],
    coda_file: Path,
) -> None:
    fixed = iofq_stage_values(iofq_values, direct_beam=None, banks=TWO_BANKS)
    check_caching(
        bindings.combined_iofq_binding,
        fixed,
        [{'run': runs} for runs in (halves, [coda_file], halves)],
        rtol=1e-5,
    )


SLIT = 'entry/instrument/slit_set_3m/bottom/target_value'


def set_log(path: Path, log: str, value: float) -> None:
    """
    Replaces the NXlog ``log`` of ``path``, a link into the source of a split, by
    one of its own, with ``value`` at the start of the run.
    """
    # Read only: through a link of a file opened to write, HDF5 opens the source
    # to write too, which fails while merged runs hold it open to read.
    with h5py.File(path, 'r') as f:
        start = np.datetime64(f['entry/start_time'].asstr()[()].removesuffix('Z'), 'ns')
        fields = {
            name: (data[()], dict(data.attrs), data.maxshape if data.ndim else None)
            for name, data in f[log].items()
        }
    fields['value'] = (np.full_like(fields['value'][0], value), *fields['value'][1:])
    fields['time'] = (
        np.full_like(fields['time'][0], start.astype(np.int64)),
        *fields['time'][1:],
    )
    with h5py.File(path, 'r+') as f:
        group = f[log]
        for name, (values, attrs, maxshape) in fields.items():
            del group[name]
            group.create_dataset(name, data=values, maxshape=maxshape).attrs.update(
                attrs
            )


def test_runs_whose_slit_differs_fail_to_combine_naming_the_slit(
    iofq_values: dict[str, Any], halves: list[Path], tmp_path: Path
) -> None:
    runs = [Path(shutil.copy(half, tmp_path)) for half in halves]
    set_log(runs[0], SLIT, -5.0)
    set_log(runs[1], SLIT, -4.0)

    with pytest.raises(MergeError, match=rf'{SLIT}: spread 1 mm exceeds error'):
        combined_iofq(iofq_values, runs, direct_beam=None, banks=['loki_detector_0'])
