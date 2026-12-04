# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The bindings on a raw file of LoKI with nine banks, against plain esssans.
"""

import re
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest
import sciline
import scipp as sc
import scippnexus as snx
from ess import loki
from ess.instruments.loki import bindings
from ess.instruments.loki.banks import iofq_over_banks
from ess.instruments.loki.specs import (
    BANKS,
    AngleRange,
    BeamCentre,
    BeamCentreParams,
    CreateMaskParams,
    DetectorImage,
    IofQ,
    IofQOutputs,
    IofQParams,
    MasksParams,
    PixelMasks,
    SubtractParams,
)
from ess.loki.workflow import DETECTOR_BANK_SIZES
from ess.reduce.masking import write_pixel_masks
from ess.sans.types import (
    BackgroundRun,
    BackgroundSubtractedIofQ,
    DirectBeam,
    Filename,
    IntensityQ,
    NeutronSourcePosition,
    NeXusDetectorName,
    Position,
    SampleRun,
    WavelengthBands,
)

from ess.spec.testing import check_caching

from .conftest import esssans_workflow

TWO_BANKS = ['loki_detector_0', 'loki_detector_1']
ON_AXIS = BeamCentre(x=0.0, y=0.0, z=1.0)


def iofq(values: dict[str, Any], **params: Any) -> IofQOutputs:
    return bindings.iofq_binding.compute(IofQParams(**(values | params)))


def assert_has_finite_non_zero_values(da: sc.DataArray) -> None:
    assert (np.isfinite(da.values) & (da.values != 0)).any()


@pytest.fixture(scope='session')
def detector(coda_detector: DetectorImage) -> DetectorImage:
    return coda_detector


@pytest.fixture(scope='session')
def file_masks(detector: DetectorImage, mask_file: Path) -> PixelMasks:
    return bindings.masks_binding.compute(
        MasksParams(detector=detector, mask_files=[mask_file])
    ).masks


@pytest.fixture(scope='session')
def one_bank(iofq_values: dict[str, Any], file_masks: PixelMasks) -> IofQOutputs:
    return iofq(
        iofq_values, masks=file_masks, direct_beam=None, banks=['loki_detector_0']
    )


@pytest.fixture(scope='session')
def can(iofq_values: dict[str, Any], can_file: Path, file_masks: PixelMasks) -> IofQ:
    """The I(Q) of the can file over two banks, with its own transmission run."""
    values = iofq_values | {'run': can_file, 'transmission': can_file}
    return iofq(values, masks=file_masks, direct_beam=None, banks=TWO_BANKS).iofq


@pytest.fixture(scope='session')
def two_banks(
    iofq_values: dict[str, Any], file_masks: PixelMasks, direct_beam: Path
) -> IofQOutputs:
    """The I(Q) of the coda file over two banks, with their direct beams."""
    return iofq(iofq_values, masks=file_masks, direct_beam=direct_beam, banks=TWO_BANKS)


@pytest.fixture(scope='session')
def banded(
    iofq_values: dict[str, Any], file_masks: PixelMasks, direct_beam: Path
) -> IofQOutputs:
    """As :func:`two_banks`, in four wavelength bands as well."""
    return iofq(
        iofq_values,
        masks=file_masks,
        direct_beam=direct_beam,
        banks=TWO_BANKS,
        wavelength_bands=4,
    )


def no_masks(detector: DetectorImage) -> PixelMasks:
    return PixelMasks(masks={bank: {} for bank in detector.banks})


def test_the_bank_names_are_those_of_esssans() -> None:
    assert list(DETECTOR_BANK_SIZES) == list(BANKS)


def test_the_detector_holds_the_counts_of_each_banks_events(
    detector: DetectorImage, coda_file: Path
) -> None:
    assert list(detector.banks) == list(BANKS)
    with h5py.File(coda_file) as f:
        for bank, counts in detector.banks.items():
            sizes = DETECTOR_BANK_SIZES[bank]
            assert counts.dims == tuple(sizes)
            assert {d: s for d, s in sizes.items() if s > 0}.items() <= (
                counts.sizes.items()
            )
            assert set(counts.coords) == {'position', 'detector_number'}
            events = f[f'entry/instrument/{bank}/data/event_id'][()]
            numbers = counts.coords['detector_number'].values
            expected = np.bincount(events, minlength=numbers.max() + 1)[numbers]
            assert counts.sum().value == events.size > 0
            assert np.array_equal(counts.values, expected)
            assert np.array_equal(counts.variances, expected)


def test_the_detector_holds_the_positions_of_sample_and_source(
    detector: DetectorImage, coda_file: Path
) -> None:
    workflow = loki.LokiWorkflow()
    workflow[Filename[SampleRun]] = str(coda_file)
    sample = workflow.compute(Position[snx.NXsample, SampleRun])
    source = workflow.compute(NeutronSourcePosition[SampleRun])
    assert sc.identical(detector.sample_position, sample)
    assert sc.identical(detector.source_position, source)


def test_masks_from_a_file_are_by_bank_in_the_dims_the_file_gives(
    file_masks: PixelMasks,
) -> None:
    masks = file_masks.masks
    assert list(masks) == list(BANKS)
    assert sc.identical(
        masks['loki_detector_0']['beamstop'],
        sc.array(dims=['tube'], values=np.arange(56) < 10),
    )
    assert sc.identical(
        masks['loki_detector_1']['broken'],
        sc.array(dims=['layer'], values=[False, False, False, True]),
    )
    assert all(masks[bank] == {} for bank in BANKS[2:])


def test_without_mask_files_no_pixel_is_masked(detector: DetectorImage) -> None:
    outputs = bindings.masks_binding.compute(
        MasksParams(detector=detector, mask_files=[])
    )
    assert outputs.masks.masks == {bank: {} for bank in BANKS}


def test_a_file_of_detector_ids_masks_those_pixels_in_any_bank(
    detector: DetectorImage, tmp_path: Path
) -> None:
    ids = {
        bank: detector.banks[bank].coords['detector_number'].values.ravel()[:n]
        for bank, n in (('loki_detector_0', 2), ('loki_detector_2', 1))
    }
    path = tmp_path / 'ids.xml'
    detids = ','.join(str(i) for values in ids.values() for i in values)
    path.write_text(
        f'<?xml version="1.0"?><detector-masking><group><detids>{detids}'
        '</detids></group></detector-masking>'
    )
    masks = bindings.masks_binding.compute(
        MasksParams(detector=detector, mask_files=[path])
    ).masks.masks
    assert {bank: int(m['ids.xml'].sum().value) for bank, m in masks.items()} == {
        bank: len(ids.get(bank, ())) for bank in BANKS
    }


@pytest.mark.parametrize(
    ('masks', 'error', 'match'),
    [
        (
            {'loki_detector_9': {'m': sc.array(dims=['tube'], values=[True])}},
            ValueError,
            'unknown banks',
        ),
        (
            {'loki_detector_0': {'m': sc.array(dims=['tube'], values=[True] * 60)}},
            sc.DimensionError,
            'not part of the sizes',
        ),
        (
            {'loki_detector_0': {'m': sc.array(dims=['wire'], values=[True])}},
            sc.DimensionError,
            'not part of the sizes',
        ),
    ],
)
def test_a_mask_file_that_does_not_fit_the_detector_is_refused(
    detector: DetectorImage,
    tmp_path: Path,
    masks: dict[str, dict[str, sc.Variable]],
    error: type[Exception],
    match: str,
) -> None:
    path = tmp_path / 'masks.nxs'
    write_pixel_masks(path, masks, instrument='LOKI')
    with pytest.raises(error, match=match):
        bindings.masks_binding.compute(
            MasksParams(detector=detector, mask_files=[path])
        )


def test_two_files_that_give_one_mask_of_a_bank_are_refused(
    detector: DetectorImage, mask_file: Path, tmp_path: Path
) -> None:
    copy = tmp_path / 'copy.nxs'
    copy.write_bytes(mask_file.read_bytes())
    with pytest.raises(ValueError, match='Several mask files'):
        bindings.masks_binding.compute(
            MasksParams(detector=detector, mask_files=[mask_file, copy])
        )


def test_two_files_of_differently_named_masks_give_both(
    detector: DetectorImage, mask_file: Path, tmp_path: Path
) -> None:
    other = tmp_path / 'other.nxs'
    edge = sc.array(dims=['tube'], values=np.arange(56) >= 50)
    write_pixel_masks(other, {'loki_detector_0': {'edge': edge}}, instrument='LOKI')

    masks = bindings.masks_binding.compute(
        MasksParams(detector=detector, mask_files=[mask_file, other])
    ).masks.masks

    assert set(masks['loki_detector_0']) == {'beamstop', 'edge'}
    assert sc.identical(masks['loki_detector_0']['edge'], edge)
    assert set(masks['loki_detector_1']) == {'broken'}


def test_a_beam_centre_from_counts_without_a_beam_is_refused(
    detector: DetectorImage, file_masks: PixelMasks
) -> None:
    # The counts of the coda file are noise, so the finder's cutoff leaves no pixel.
    with pytest.raises(ValueError, match='loki_detector_0 is not finite'):
        bindings.beam_centre_binding.compute(
            BeamCentreParams(detector=detector, masks=file_masks)
        )


def detector_image(position: sc.Variable, counts: sc.Variable) -> DetectorImage:
    """A detector of only the rear bank, with the sample at the origin."""
    return DetectorImage(
        banks={'loki_detector_0': sc.DataArray(counts, coords={'position': position})},
        sample_position=sc.vector([0.0, 0.0, 0.0], unit='m'),
        source_position=sc.vector([0.0, 0.0, -23.5], unit='m'),
    )


def gaussian_on_rear_bank(x0: float, y0: float) -> DetectorImage:
    """A rear bank at z = 5 m whose counts are a Gaussian around ``x0, y0``."""
    x, y = np.meshgrid(np.linspace(-0.5, 0.5, 101), np.linspace(-0.5, 0.5, 101))
    position = sc.vectors(
        dims=['tube', 'pixel'],
        values=np.stack([x, y, np.full_like(x, 5.0)], axis=-1),
        unit='m',
    )
    counts = 1000 * np.exp(-((x - x0) ** 2 + (y - y0) ** 2) / 0.02)
    return detector_image(position, sc.array(dims=position.dims, values=counts))


def test_the_beam_centre_is_the_centre_of_mass_of_the_rear_bank() -> None:
    detector = gaussian_on_rear_bank(0.05, -0.03)
    outputs = bindings.beam_centre_binding.compute(
        BeamCentreParams(detector=detector, masks=no_masks(detector))
    )
    assert outputs.centre.x == pytest.approx(0.05)
    assert outputs.centre.y == pytest.approx(-0.03)
    assert outputs.centre.z == pytest.approx(5.0)


def test_a_beam_centre_without_counts_outside_the_masks_is_refused() -> None:
    detector = gaussian_on_rear_bank(0.0, 0.0)
    everything = sc.ones(sizes=detector.banks['loki_detector_0'].sizes, dtype=bool)
    masks = PixelMasks(masks={'loki_detector_0': {'all': everything}})
    with pytest.raises(ValueError, match='no counts outside the masks'):
        bindings.beam_centre_binding.compute(
            BeamCentreParams(detector=detector, masks=masks)
        )


def angle_mask(
    detector: DetectorImage,
    centre: BeamCentre,
    ranges: list[AngleRange],
    base: PixelMasks | None = None,
) -> PixelMasks:
    return bindings.create_mask_binding.compute(
        CreateMaskParams(
            detector=detector, beam_centre=centre, base=base, shapes=ranges
        )
    ).masks


def test_an_angle_range_masks_the_pixels_at_those_angles_in_every_bank(
    detector: DetectorImage,
) -> None:
    ranges = [AngleRange(start=1.0, stop=2.0), AngleRange(start=3.0, stop=4.0)]
    masks = angle_mask(detector, ON_AXIS, ranges).masks
    assert list(masks) == list(BANKS)
    for bank, counts in detector.banks.items():
        (mask,) = masks[bank].values()
        # The sample of the coda file is at the origin.
        position = counts.coords['position']
        angle = np.degrees(
            np.arctan2(
                np.hypot(position.fields.x.values, position.fields.y.values),
                position.fields.z.values,
            )
        )
        assert mask.sizes == counts.sizes
        assert np.array_equal(
            mask.values, ((1 <= angle) & (angle < 2)) | ((3 <= angle) & (angle < 4))
        )
    assert masks['loki_detector_0']['angle ranges'].values.any()


def two_pixels(sample_z: float, *positions: list[float]) -> DetectorImage:
    detector = detector_image(
        sc.vectors(dims=['pixel'], values=positions, unit='m'),
        sc.ones(sizes={'pixel': len(positions)}),
    )
    return detector.model_copy(
        update={'sample_position': sc.vector([0.0, 0.0, sample_z], unit='m')}
    )


def test_an_angle_is_measured_from_the_sample() -> None:
    # 0 and 90 degrees from the sample at z = 1, but 0 and 45 from the origin.
    detector = two_pixels(1.0, [0.0, 0.0, 2.0], [1.0, 0.0, 1.0])
    masks = angle_mask(detector, ON_AXIS, [AngleRange(start=0.0, stop=60.0)])
    (mask,) = masks.masks['loki_detector_0'].values()
    assert mask.values.tolist() == [True, False]


def test_an_angle_range_holds_its_start_but_not_its_stop() -> None:
    detector = two_pixels(0.0, [0.0, 0.0, 1.0], [1.0, 0.0, 0.0])
    masks = angle_mask(detector, ON_AXIS, [AngleRange(start=0.0, stop=90.0)])
    (mask,) = masks.masks['loki_detector_0'].values()
    assert mask.values.tolist() == [True, False]


def test_an_angle_is_measured_from_the_beam_centre(
    detector: DetectorImage, beam_centre: BeamCentre
) -> None:
    masks = angle_mask(detector, beam_centre, [AngleRange(start=0.0, stop=1.0)])
    (mask,) = masks.masks['loki_detector_0'].values()
    position = detector.banks['loki_detector_0'].coords['position']
    # The beam centre is given at about the distance of the rear bank.
    assert position.fields.x.values[mask.values].mean() == pytest.approx(
        beam_centre.x, abs=2e-3
    )
    assert position.fields.y.values[mask.values].mean() == pytest.approx(
        beam_centre.y, abs=2e-3
    )


def test_an_angle_mask_adds_to_the_masks_given_and_shares_no_memory_with_them(
    detector: DetectorImage, file_masks: PixelMasks, beam_centre: BeamCentre
) -> None:
    masks = angle_mask(
        detector, beam_centre, [AngleRange(start=0.0, stop=1.0)], base=file_masks
    ).masks
    for bank, name in (('loki_detector_0', 'beamstop'), ('loki_detector_1', 'broken')):
        given = file_masks.masks[bank][name]
        assert set(masks[bank]) == {name, 'angle ranges'}
        assert sc.identical(masks[bank][name], given)
        assert not np.shares_memory(masks[bank][name].values, given.values)


def test_a_second_angle_mask_keeps_the_ranges_of_the_first(
    detector: DetectorImage, beam_centre: BeamCentre
) -> None:
    first = AngleRange(start=0.0, stop=1.0)
    second = AngleRange(start=2.0, stop=3.0)
    both = angle_mask(detector, beam_centre, [first, second]).masks
    chained = angle_mask(
        detector,
        beam_centre,
        [second],
        base=angle_mask(detector, beam_centre, [first]),
    ).masks
    for bank in BANKS:
        assert chained[bank].keys() == both[bank].keys() == {'angle ranges'}
        assert sc.identical(chained[bank]['angle ranges'], both[bank]['angle ranges'])


def test_an_angle_mask_over_masks_without_a_bank_of_the_detector_is_refused() -> None:
    detector = two_pixels(0.0, [0.0, 0.0, 1.0], [1.0, 0.0, 0.0])
    with pytest.raises(ValueError, match='no entry for the bank loki_detector_0'):
        angle_mask(
            detector, ON_AXIS, [AngleRange(start=0.0, stop=1.0)], PixelMasks(masks={})
        )


def test_iofq_is_that_of_the_sample_run_of_plain_esssans(
    one_bank: IofQOutputs, iofq_values: dict[str, Any], mask_file: Path
) -> None:
    workflow = esssans_workflow(iofq_values, [mask_file])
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
    file_masks: PixelMasks,
    mask_file: Path,
    can_file: Path,
    can: IofQ,
) -> None:
    sample = iofq(iofq_values, masks=file_masks, direct_beam=None, banks=TWO_BANKS)
    outputs = bindings.subtract_binding.compute(
        SubtractParams(sample=sample.iofq, background=can)
    )

    workflow = esssans_workflow(iofq_values, [mask_file], can=can_file)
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


def test_iofq_gives_each_bank_its_own_masks_and_direct_beam(
    two_banks: IofQOutputs,
    iofq_values: dict[str, Any],
    mask_file: Path,
    direct_beam_curves: dict[str, sc.DataArray],
) -> None:
    # esssans reads the masks of each bank from the file.
    expected = plain_iofq(
        esssans_workflow(iofq_values, [mask_file]), direct_beam_curves
    )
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
    mask_file: Path,
    direct_beam_curves: dict[str, sc.DataArray],
) -> None:
    workflow = esssans_workflow(iofq_values, [mask_file])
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
    iofq_values: dict[str, Any], file_masks: PixelMasks, bands: int, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        iofq(
            iofq_values,
            masks=file_masks,
            direct_beam=None,
            banks=['loki_detector_0'],
            wavelength_bands=bands,
        )


def test_iofq_by_default_sums_all_nine_banks(
    iofq_values: dict[str, Any], file_masks: PixelMasks
) -> None:
    outputs = iofq(iofq_values, masks=file_masks, direct_beam=None)
    assert_has_finite_non_zero_values(outputs.iofq.intensity)


def test_the_masks_of_a_bank_leave_out_pixels_of_that_bank_only(
    iofq_values: dict[str, Any],
    detector: DetectorImage,
    file_masks: PixelMasks,
    one_bank: IofQOutputs,
) -> None:
    other = 'loki_detector_1'
    everything = sc.ones(sizes=detector.banks[other].sizes, dtype=bool)
    masks = PixelMasks(masks={**file_masks.masks, other: {'all': everything}})
    outputs = iofq(iofq_values, masks=masks, direct_beam=None, banks=TWO_BANKS)
    assert sc.identical(outputs.iofq.intensity, one_bank.iofq.intensity, equal_nan=True)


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
    file_masks: PixelMasks,
    banks: list[str],
    match: str,
) -> None:
    fixed = iofq_stage_values(
        iofq_values, masks=file_masks, direct_beam=None, banks=banks
    )
    with pytest.raises(ValueError, match=match):
        bindings.iofq_binding.make_stage(fixed, ('run',))


def test_iofq_refuses_a_direct_beam_file_without_a_bank_of_the_request(
    iofq_values: dict[str, Any], file_masks: PixelMasks, direct_beam: Path
) -> None:
    fixed = iofq_stage_values(
        iofq_values,
        masks=file_masks,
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
    file_masks: PixelMasks,
    direct_beam: Path,
    coda_file: Path,
    can_file: Path,
    bands: int | None,
) -> None:
    fixed = iofq_stage_values(
        iofq_values,
        masks=file_masks,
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


def test_masks_of_another_shape_are_refused(
    iofq_values: dict[str, Any], detector: DetectorImage
) -> None:
    masks = no_masks(detector)
    masks.masks['loki_detector_0'] = {
        'wrong': sc.array(dims=['pixel'], values=[True, False])
    }
    with pytest.raises(sc.DimensionError):
        iofq(iofq_values, masks=masks, direct_beam=None, banks=['loki_detector_0'])
