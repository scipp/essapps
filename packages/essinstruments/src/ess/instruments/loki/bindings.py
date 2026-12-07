# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The bindings of LoKI's specs over esssans.

The detector, the masks, and the beam centre are function bindings. They loop over
the banks of the detector, each a value of esssans' ``NeXusDetectorName``. The
masks and the beam centre read the detector, and esssans' beam-centre finder
accepts a whole workflow. The functions that read the detector set what it holds
in esssans' workflow, in place of the file.

I(Q) is a pipeline binding, so that it can run in stages. Its stages are those of
:func:`.banks.iofq_over_banks`: one per bank, and a final one over the sums. The
masks and the direct beam reach each bank through providers that read
``NeXusDetectorName``, so that the masks may be a blank. This replaces esssans'
providers that read them from files. The run of a request, a sample or a can, is
esssans' ``SampleRun``. The subtraction of a can is a function binding of its
own, of two records of I(Q), that calls esssans' provider of
``BackgroundSubtractedIofQ``.

I(Q) in wavelength bands is computed in the same pass as I(Q). esssans'
``WavelengthBands`` hold the whole wavelength range as band 0, the I(Q) of the
request, and the bands after it.

The bank histogram reads the events of a raw ESS file directly, without esssans,
so that it works on files that esssans cannot read yet.
"""

from collections.abc import Mapping, Sequence
from functools import cache, reduce
from itertools import pairwise
from operator import or_
from pathlib import Path
from typing import Any, NewType

import numpy as np
import sciline
import scipp as sc
import scippnexus as snx
from ess import sans
from ess.loki import LokiWorkflow
from ess.reduce.nexus import open_nexus_file
from ess.sans import i_of_q
from ess.sans.types import (
    BackgroundRun,
    BeamCenter,
    CorrectedDetector,
    CorrectForGravity,
    DetectorMasks,
    DirectBeam,
    EmptyBeamRun,
    EmptyDetector,
    Filename,
    IntensityQ,
    Measurement,
    NeutronSourcePosition,
    NeXusDetectorName,
    Numerator,
    PixelMaskFilenames,
    Position,
    QBins,
    RawDetector,
    ReturnEvents,
    SampleRun,
    TransmissionFraction,
    TransmissionRun,
    UncertaintyBroadcastMode,
    WavelengthBands,
    WavelengthBins,
)
from ess.sans.types import PixelMasks as FileMasks

from ess.spec import function_binding
from ess.spec.conversions import edges_to_variable
from ess.spec.parameters import QEdges, WavelengthEdges
from ess.spec.pipeline import Cut, PipelineBinding

from .banks import iofq_over_banks
from .specs import (
    BANK_HISTOGRAM,
    BANKS,
    BEAM_CENTRE,
    BEAM_CENTRE_BANK,
    CALIBRATED_DETECTOR,
    CREATE_MASK,
    IOFQ,
    MASKS,
    SUBTRACT,
    BankHistogramOutputs,
    BankHistogramParams,
    BeamCentre,
    BeamCentreOutputs,
    BeamCentreParams,
    CalibratedDetectorOutputs,
    CalibratedDetectorParams,
    Corrections,
    CreateMaskParams,
    DetectorImage,
    IofQ,
    MasksOutputs,
    MasksParams,
    PixelMasks,
    SubtractedIofQ,
    SubtractOutputs,
    SubtractParams,
)

_ANGLE_RANGES = 'angle ranges'
"""The name of the mask of the angle ranges of a record."""

DirectBeams = NewType('DirectBeams', sc.DataGroup)
"""The direct-beam function of each bank, by bank."""

WavelengthBandCount = NewType('WavelengthBandCount', int)
"""The number of wavelength bands of I(Q)."""

IofQBands = NewType('IofQBands', sc.DataArray)
"""I(Q) of each wavelength band, over ``(band, Q)``."""


@cache
def _base_workflow() -> sciline.Pipeline:
    """The workflow of esssans, built once per process. Requests change a copy."""
    # Building it is slow: sciline inserts each generic key, about 1000 here, as a
    # node of a networkx graph, and rebuilds the graph at each assignment. If that
    # becomes cheap, build a workflow per request instead.
    return LokiWorkflow()


def _workflow() -> sciline.Pipeline:
    """A copy of the workflow of esssans, for one request to change."""
    return _base_workflow().copy()


def _bank_masks(masks: PixelMasks, bank: str) -> dict[str, sc.Variable]:
    if (bank_masks := masks.masks.get(bank)) is None:
        raise ValueError(
            f'the masks hold no entry for the bank {bank}; give masks with an '
            'entry for every bank of the detector, {} for a bank without masks'
        )
    return bank_masks


def load_detector(params: CalibratedDetectorParams) -> CalibratedDetectorOutputs:
    workflow = _workflow()
    workflow[Filename[SampleRun]] = str(params.run)
    sample = Position[snx.NXsample, SampleRun]
    source = NeutronSourcePosition[SampleRun]
    positions = workflow.compute((sample, source))
    banks = {}
    for bank in BANKS:
        workflow[NeXusDetectorName] = bank
        banks[bank] = _counts(workflow.compute(RawDetector[SampleRun]))
    return CalibratedDetectorOutputs(
        detector=DetectorImage(
            banks=banks,
            sample_position=positions[sample],
            source_position=positions[source],
        )
    )


def _counts(events: sc.DataArray) -> sc.DataArray:
    """The counts per pixel, with each pixel's position and detector number."""
    return sc.DataArray(
        events.bins.sum().data,
        coords={name: events.coords[name] for name in ('position', 'detector_number')},
    )


def compute_masks(params: MasksParams) -> MasksOutputs:
    banks = params.detector.banks
    masks: dict[str, dict[str, sc.Variable]] = {bank: {} for bank in banks}
    if params.mask_files:
        # esssans raises for a bank that LoKI does not have, for a mask that does
        # not fit the dims of its bank, and for two files that give one mask.
        workflow = _workflow()
        workflow[PixelMaskFilenames] = [str(path) for path in params.mask_files]
        workflow[FileMasks] = workflow.compute(FileMasks)  # reads the files once
        for bank, counts in banks.items():
            workflow[NeXusDetectorName] = bank
            workflow[EmptyDetector[SampleRun]] = counts
            masks[bank] = dict(workflow.compute(DetectorMasks))
    return MasksOutputs(masks=PixelMasks(masks=masks))


def find_beam_centre(params: BeamCentreParams) -> BeamCentreOutputs:
    detector = params.detector
    bank = BEAM_CENTRE_BANK
    counts = detector.banks[bank].assign_masks(_bank_masks(params.masks, bank))
    # The finder raises its cutoff until pixels are left, so without any it never ends.
    if not counts.sum().value > 0:
        raise ValueError(
            f'no counts outside the masks of {bank} to find a beam centre from'
        )
    workflow = _workflow()
    workflow[Position[snx.NXsample, SampleRun]] = detector.sample_position
    workflow[NeutronSourcePosition[SampleRun]] = detector.source_position
    # The finder sums the dimensions that the positions lack. Otherwise it expects
    # events.
    workflow[CorrectedDetector[SampleRun, Numerator]] = sc.concat([counts], 'summed')
    centre = sans.beam_center_from_center_of_mass(workflow).to(unit='m')
    x, y, z = (centre.fields.x.value, centre.fields.y.value, centre.fields.z.value)
    if not np.isfinite([x, y, z]).all():
        raise ValueError(
            f'the centre of mass of the counts on {bank} is not finite, ({x}, {y}, '
            f'{z}): the counts outside the masks show no beam; type in a beam centre'
        )
    return BeamCentreOutputs(centre=BeamCentre(x=x, y=y, z=z))


def _angle_to_beam(
    position: sc.Variable, sample_position: sc.Variable, centre: BeamCentre
) -> sc.Variable:
    """The angle of each pixel to the beam, seen from the sample, in degrees."""
    to_pixel = position - sample_position
    beam = sc.vector([centre.x, centre.y, centre.z], unit='m')
    angle = sc.atan2(y=sc.norm(sc.cross(beam, to_pixel)), x=sc.dot(beam, to_pixel))
    return angle.to(unit='deg')


def create_mask(params: CreateMaskParams) -> MasksOutputs:
    detector = params.detector
    masks = {}
    for bank, counts in detector.banks.items():
        angle = _angle_to_beam(
            counts.coords['position'], detector.sample_position, params.beam_centre
        )
        mask = reduce(
            or_,
            (
                (angle >= sc.scalar(s.start, unit='deg'))
                & (angle < sc.scalar(s.stop, unit='deg'))
                for s in params.shapes
            ),
        )
        base = {} if params.base is None else _bank_masks(params.base, bank)
        bank_masks = {name: value.copy() for name, value in base.items()}
        if _ANGLE_RANGES in bank_masks:
            mask = mask | bank_masks[_ANGLE_RANGES]
        bank_masks[_ANGLE_RANGES] = mask
        masks[bank] = bank_masks
    return MasksOutputs(masks=PixelMasks(masks=masks))


def _detector_masks(masks: PixelMasks, bank: NeXusDetectorName) -> DetectorMasks:
    return DetectorMasks(_bank_masks(masks, bank))


def _direct_beam(beams: DirectBeams, bank: NeXusDetectorName) -> DirectBeam:
    return DirectBeam(beams[bank])


def read_direct_beams(path: Path) -> sc.DataGroup:
    """
    Returns the direct-beam function of each bank, by bank, from a file.

    The format is an assumption of this module: a ``sc.DataGroup``, written by
    ``sc.io.save_hdf5``, that maps the name of each bank to a dimensionless
    ``DataArray`` over ``wavelength``. Each array is what esssans'
    ``load_direct_beam`` returns for one bank.

    Raises
    ------
    ValueError
        If the file does not hold a ``sc.DataGroup``, or holds a curve that is
        not a dimensionless ``DataArray`` over ``wavelength``.
    """
    beams = sc.io.load_hdf5(path)
    if not isinstance(beams, sc.DataGroup):
        raise ValueError(
            f'{path.name}: a direct-beam file holds a DataGroup of a curve per bank, '
            f'not a {type(beams).__name__}; write one with '
            'sc.DataGroup({bank: curve, ...}).save_hdf5(path)'
        )
    for bank, curve in beams.items():
        if not (
            isinstance(curve, sc.DataArray)
            and curve.dims == ('wavelength',)
            and curve.unit == sc.units.dimensionless
        ):
            found = (
                f'a DataArray over {curve.dims} in {curve.unit}'
                if isinstance(curve, sc.DataArray)
                else f'a {type(curve).__name__}'
            )
            raise ValueError(
                f'{path.name}: the direct beam of {bank} is {found}; give a '
                'dimensionless DataArray over wavelength'
            )
    return beams


def _beam_center(centre: BeamCentre) -> BeamCenter:
    return BeamCenter(sc.vector([centre.x, centre.y, centre.z], unit='m'))


def _wavelength_bins(edges: WavelengthEdges) -> WavelengthBins:
    return WavelengthBins(edges_to_variable(edges, dim='wavelength'))


def _q_bins(edges: QEdges) -> QBins:
    return QBins(edges_to_variable(edges, dim='Q'))


def _correct_for_gravity(corrections: Corrections) -> CorrectForGravity:
    return CorrectForGravity(corrections.gravity)


def _uncertainties(corrections: Corrections) -> UncertaintyBroadcastMode:
    return UncertaintyBroadcastMode[corrections.uncertainties]


def _describe_edges(edges: sc.Variable) -> str:
    """Bin edges in words; two edges, such as I(Q)'s wavelength range, as a range."""
    bins = f'{edges.size - 1} bins ' if edges.size > 2 else ''
    return f'{bins}from {edges[0].value:g} to {edges[-1].value:g} {edges.unit}'


_PARAM_OF_COORD = {'Q': 'q', 'wavelength': 'wavelength'}
"""The parameter of I(Q) that sets each coordinate of its intensity."""


def _check_bins(intensity: sc.DataArray, background: IofQ) -> None:
    """Raises unless ``background`` has the coordinates of ``intensity``."""
    for name, coord in intensity.coords.items():
        other = background.intensity.coords[name]
        if not sc.identical(coord, other):
            raise ValueError(
                f'the {name} bins of the background, {_describe_edges(other)}, '
                f'differ from those of the run, {_describe_edges(coord)}; reduce the '
                f'background, run {background.run}, with the same '
                f'{_PARAM_OF_COORD.get(name, name)}'
            )


def _iofq(
    intensity: IntensityQ[SampleRun], measurement: Measurement[SampleRun]
) -> IofQ:
    return IofQ(
        intensity=intensity, title=measurement.title, run=measurement.run_number
    )


def _wavelength_bands(
    bins: WavelengthBins, count: WavelengthBandCount
) -> WavelengthBands:
    """
    Band 0, the whole range of ``bins``, then ``count`` bands of consecutive bins,
    as equal in number as can be.

    esssans computes I(Q) of each band in one go, so band 0 is the I(Q) of a request
    without bands. The edges of the bands are edges of ``bins``, so esssans does not
    move them.
    """
    num_bins = bins.size - 1
    if count > num_bins:
        raise ValueError(
            f'wavelength_bands is {count}, more than the {num_bins} wavelength '
            'bins; give at most wavelength.num_bins bands'
        )
    edges = bins.values[np.round(np.linspace(0, num_bins, count + 1)).astype(int)]
    ranges = [(edges[0], edges[-1]), *pairwise(edges)]
    return WavelengthBands(
        sc.array(dims=['band', 'wavelength'], values=ranges, unit=bins.unit)
    )


def _iofq_of_band_0(
    intensity: IntensityQ[SampleRun], measurement: Measurement[SampleRun]
) -> IofQ:
    """The I(Q) of band 0 of :func:`_wavelength_bands`, the whole range."""
    # A copy, so that the outputs share no memory.
    return _iofq(IntensityQ[SampleRun](intensity['band', 0].copy()), measurement)


def _iofq_bands(intensity: IntensityQ[SampleRun]) -> IofQBands:
    """The I(Q) of the bands of :func:`_wavelength_bands` but band 0."""
    return IofQBands(intensity['band', 1:].copy())


def _iofq_pipeline(fixed: Mapping[str, Any]) -> sciline.Pipeline:
    banks = fixed['banks']
    if unknown := [bank for bank in banks if bank not in BANKS]:
        raise ValueError(f'banks: LoKI has no banks {unknown}; it has {list(BANKS)}')
    pipeline = _workflow()
    for provider in (
        _detector_masks,
        _beam_center,
        _wavelength_bins,
        _q_bins,
        _correct_for_gravity,
        _uncertainties,
        _iofq,
    ):
        pipeline.insert(provider)
    pipeline[ReturnEvents] = False
    if (path := fixed['direct_beam']) is None:
        pipeline[DirectBeam] = None
    else:
        beams = read_direct_beams(path)
        if missing := [bank for bank in banks if bank not in beams]:
            raise ValueError(f'{path.name} holds no direct beam of the banks {missing}')
        pipeline.insert(_direct_beam)
        pipeline[DirectBeams] = DirectBeams(beams)
    if (count := fixed['wavelength_bands']) is not None:
        for provider in (_wavelength_bands, _iofq_of_band_0, _iofq_bands):
            pipeline.insert(provider)
        pipeline[WavelengthBandCount] = WavelengthBandCount(count)
    return pipeline


def _iofq_over_banks(
    fixed: Mapping[str, Any],
    pipeline: sciline.Pipeline,
    outputs: Sequence[Any],
    inputs: Sequence[Any],
) -> Cut:
    return iofq_over_banks(
        pipeline, fixed['banks'], inputs=tuple(inputs), outputs=tuple(outputs)
    )


def subtract(params: SubtractParams) -> SubtractOutputs:
    sample, background = params.sample, params.background
    _check_bins(sample.intensity, background)
    intensity = i_of_q.subtract_background(
        IntensityQ[SampleRun](sample.intensity),
        IntensityQ[BackgroundRun](background.intensity),
        ReturnEvents(False),
    )
    return SubtractOutputs(
        iofq=SubtractedIofQ(
            intensity=intensity,
            title=sample.title,
            run=sample.run,
            background_run=background.run,
        )
    )


def histogram_bank(params: BankHistogramParams) -> BankHistogramOutputs:
    """
    Returns the events of ``loki_detector_<bank>`` histogrammed by
    ``event_time_offset``.

    ``bins`` bins of equal width span the earliest to the latest event. The
    variance of each count equals the count.

    Raises
    ------
    ValueError
        If the file has no such bank, or the bank has no events.
    """
    name = 'event_time_offset'
    path = f'entry/instrument/loki_detector_{params.bank}/detector_events/{name}'
    # As esssans does: open_nexus_file skips locking on a read-only file system,
    # such as that of raw files at ESS.
    with open_nexus_file(params.run) as f:
        if path not in f:
            raise ValueError(f'{params.run.name} has no {path}')
        offsets = f[path][()]
    if not offsets.size:
        raise ValueError(f'bank {params.bank} of {params.run.name} holds no events')
    counts, edges = np.histogram(offsets.values, bins=params.bins)
    counts = counts.astype(np.float64)
    histogram = sc.DataArray(
        sc.array(dims=[name], values=counts, variances=counts, unit='counts'),
        coords={name: sc.array(dims=[name], values=edges, unit=offsets.unit)},
    )
    return BankHistogramOutputs(histogram=histogram)


detector_binding = function_binding(CALIBRATED_DETECTOR, load_detector)
masks_binding = function_binding(MASKS, compute_masks)
beam_centre_binding = function_binding(BEAM_CENTRE, find_beam_centre)
create_mask_binding = function_binding(CREATE_MASK, create_mask)
bank_histogram_binding = function_binding(BANK_HISTOGRAM, histogram_bank)
subtract_binding = function_binding(SUBTRACT, subtract)
iofq_binding = PipelineBinding(
    IOFQ,
    _iofq_pipeline,
    keys={
        'run': (Filename[SampleRun],),
        'transmission': (Filename[TransmissionRun[SampleRun]],),
        'empty_beam': (Filename[EmptyBeamRun],),
        'direct_beam': (),
        'banks': (),
        'wavelength_bands': (),
        'transmission_fraction': (TransmissionFraction[SampleRun],),
        'iofq_bands': (IofQBands,),
    },
    make_cut=_iofq_over_banks,
)

BINDINGS = [
    detector_binding,
    masks_binding,
    beam_centre_binding,
    create_mask_binding,
    iofq_binding,
    subtract_binding,
    bank_histogram_binding,
]
