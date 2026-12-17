# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The bindings of LoKI's specs over esssans.

The beam centre is a function binding. It loads the counts of the rear bank of a
run and gives them to esssans' beam-centre finder, which accepts a whole workflow.

I(Q) is a pipeline binding, so that it can run in stages. Its stages are those of
:func:`.banks.iofq_over_banks`: one per bank, and a final one over the sums. The
direct beam reaches each bank through a provider that reads
``NeXusDetectorName``. This replaces esssans' provider that reads it from a file.
No pixel is masked. The run of a request, a sample or a can, is
esssans' ``SampleRun``.

Combined I(Q) is the pipeline of I(Q), with the runs read as one ``SampleRun``:
one run by its path, several as ``ess.reduce``'s ``MergedRuns``, which read the
files without writing a merged file. The run number of the result lists every
run, from the list of runs that ``MergedRuns`` adds to the entry.

The subtraction of a can is a function binding of its own, of two records of
I(Q), that calls esssans' provider of ``BackgroundSubtractedIofQ``.

I(Q) in wavelength bands is computed in the same pass as I(Q). esssans'
``WavelengthBands`` hold the whole wavelength range as band 0, the I(Q) of the
request, and the bands after it.

The bank histogram and the run summary read a raw ESS file directly, without
esssans, so that they work on files that esssans cannot read yet. The run summary
reads no event: only the sizes of the datasets of the events, and the index of
the first event of each pulse.
"""

import re
from collections.abc import Mapping, Sequence
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import Any, NewType

import h5py
import numpy as np
import sciline
import scipp as sc
import scippnexus as snx
from ess import sans
from ess.loki import LokiWorkflow
from ess.reduce.nexus import open_nexus_file
from ess.reduce.nexus.merge import MergedRuns, MergeRules, Rule
from ess.reduce.nexus.types import NeXusFileSpec
from ess.sans import i_of_q
from ess.sans.types import (
    BackgroundRun,
    BeamCenter,
    CorrectedDetector,
    CorrectForGravity,
    DetectorMasks,
    DirectBeam,
    EmptyBeamRun,
    Filename,
    IntensityQ,
    Measurement,
    NeXusDetectorName,
    Numerator,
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
    COMBINED_IOFQ,
    IOFQ,
    RUN_SUMMARY,
    SUBTRACT,
    BankHistogramOutputs,
    BankHistogramParams,
    BeamCentre,
    BeamCentreOutputs,
    BeamCentreParams,
    Corrections,
    IofQ,
    RunInfo,
    RunSummaryOutputs,
    RunSummaryParams,
    SubtractedIofQ,
    SubtractOutputs,
    SubtractParams,
)

DirectBeams = NewType('DirectBeams', sc.DataGroup)
"""The direct-beam function of each bank, by bank."""

WavelengthBandCount = NewType('WavelengthBandCount', int)
"""The number of wavelength bands of I(Q)."""

IofQBands = NewType('IofQBands', sc.DataArray)
"""I(Q) of each wavelength band, over ``(band, Q)``."""

SampleRunFiles = NewType('SampleRunFiles', list[Path])
"""The files of the runs that combined I(Q) reads as one ``SampleRun``."""

MERGE_RULES = MergeRules(
    strip_padding=True,
    rules=(
        Rule(
            paths=('/entry/instrument/*/target_value', '/entry/instrument/*_setpoint'),
            error=sc.scalar(0.0, unit='mm'),
        ),
    ),
)
"""
The rules by which combined I(Q) merges runs.

The setpoints are checked: the target of each motor, such as of a slit, a
collimator, the beamstop, the detector carriage or the sample stage, the speed and
park angle of each chopper, and the temperature of each Julabo bath. A setpoint
is one value per run, so runs whose setpoints differ at all are another
configuration, and do not merge. A tolerance of zero holds in any unit of a log.

Measured values are not checked, such as the temperature of the sample. But the
reduction fails if the runs reached different positions of a device that places the
detector or the sample, or have different chopper delays. Any other dataset that the
reduction reads must be identical in all runs.
"""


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


def _counts(events: sc.DataArray) -> sc.DataArray:
    """The counts per pixel, with each pixel's position and detector number."""
    return sc.DataArray(
        events.bins.sum().data,
        coords={name: events.coords[name] for name in ('position', 'detector_number')},
    )


def find_beam_centre(params: BeamCentreParams) -> BeamCentreOutputs:
    bank = BEAM_CENTRE_BANK
    workflow = _workflow()
    workflow[Filename[SampleRun]] = str(params.run)
    workflow[NeXusDetectorName] = bank
    counts = _counts(workflow.compute(RawDetector[SampleRun]))
    # The finder raises its cutoff until pixels are left, so without any it never ends.
    if not counts.sum().value > 0:
        raise ValueError(f'no counts on {bank} to find a beam centre from')
    # The finder sums the dimensions that the positions lack. Otherwise it expects
    # events.
    workflow[CorrectedDetector[SampleRun, Numerator]] = sc.concat([counts], 'summed')
    centre = sans.beam_center_from_center_of_mass(workflow).to(unit='m')
    x, y, z = (centre.fields.x.value, centre.fields.y.value, centre.fields.z.value)
    if not np.isfinite([x, y, z]).all():
        raise ValueError(
            f'the centre of mass of the counts on {bank} is not finite, ({x}, {y}, '
            f'{z}): the counts show no beam; type in a beam centre'
        )
    return BeamCentreOutputs(centre=BeamCentre(x=x, y=y, z=z), image=_on_plane(counts))


def _on_plane(counts: sc.DataArray) -> sc.DataArray:
    """The counts of one bank by the position of each pixel on the bank's plane."""
    pixels = counts.flatten(to='id')
    # hist needs contiguous coordinates, and a field is a view with strides.
    pixels.coords['x'] = pixels.coords['position'].fields.x.copy()
    pixels.coords['y'] = pixels.coords['position'].fields.y.copy()
    others = [c for c in pixels.coords if c not in ('x', 'y')]
    return pixels.drop_coords(others).hist(y=128, x=128)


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
        _beam_center,
        _wavelength_bins,
        _q_bins,
        _correct_for_gravity,
        _uncertainties,
        _iofq,
    ):
        pipeline.insert(provider)
    pipeline[ReturnEvents] = False
    pipeline[DetectorMasks] = DetectorMasks({})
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


def _sample_file(runs: SampleRunFiles) -> Filename[SampleRun]:
    """The file of one run, or several runs merged into one."""
    if len(runs) == 1:
        return Filename[SampleRun](runs[0])
    return Filename[SampleRun](MergedRuns(runs, MERGE_RULES))


def _measurement(file: NeXusFileSpec[SampleRun]) -> Measurement[SampleRun]:
    """
    The measurement of the file, with the run number of each run that merged
    runs combine, in the order of their start times: ``'60337, 60339'``. A run
    without a number is named by its file.
    """
    with open_nexus_file(file.value) as f:
        (entry,) = f[snx.NXentry].values()
        measurement = Measurement[SampleRun].from_nexus_entry(entry)
        if 'merged_runs' not in entry:
            return measurement
        runs = entry['merged_runs']
        numbers = [_run_number(runs[f'run_{i}']) for i in range(len(runs))]
    return measurement.model_copy(update={'run_number': ', '.join(numbers)})


def _run_number(run: snx.Group) -> str:
    """The run number of a run of ``merged_runs``, else the name of its file."""
    return run['entry_identifier' if 'entry_identifier' in run else 'file_name'][()]


def _combined_iofq_pipeline(fixed: Mapping[str, Any]) -> sciline.Pipeline:
    pipeline = _iofq_pipeline(fixed)
    pipeline.insert(_sample_file)
    pipeline.insert(_measurement)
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


TIME_BINS = 100
"""The most bins of the events over the run, of equal width."""

_BANK = re.compile(r'loki_detector_(\d+)')


def _events_of_banks(instrument: h5py.Group) -> dict[int, h5py.Group]:
    """
    The group of the events of each bank, by bank number: its child of class
    ``NXevent_data``, else ``detector_events``.
    """
    found = {}
    for name, bank in instrument.items():
        if not ((match := _BANK.fullmatch(name)) and isinstance(bank, h5py.Group)):
            continue
        classed = [
            group
            for group in bank.values()
            if isinstance(group, h5py.Group)
            and group.attrs.get('NX_class') in ('NXevent_data', b'NXevent_data')
        ]
        events = classed[0] if classed else bank.get('detector_events')
        if isinstance(events, h5py.Group):
            found[int(match.group(1))] = events
    return dict(sorted(found.items()))


def _event_count(events: h5py.Group) -> int | None:
    """The length of a dataset of one value per event; None without one."""
    for name in ('event_id', 'event_time_offset'):
        if isinstance(data := events.get(name), h5py.Dataset):
            return data.shape[0]
    return None


def _events_by_time(
    banks: Mapping[int, h5py.Group], counts: Mapping[int, int]
) -> sc.DataArray | None:
    """
    The events of ``banks`` by the time of their pulse, in :data:`TIME_BINS`
    bins, or a bin per pulse if there are fewer pulses; None if a bank lacks
    ``event_index`` or ``event_time_zero``, or has not one of each per pulse.
    """
    pulses, weights = [], []
    for bank, events in banks.items():
        index, zero = events.get('event_index'), events.get('event_time_zero')
        if not (isinstance(index, h5py.Dataset) and isinstance(zero, h5py.Dataset)):
            return None
        if index.shape != zero.shape:
            return None
        unit = zero.attrs.get('units', 'ns')
        unit = unit.decode() if isinstance(unit, bytes) else unit
        times = sc.array(dims=['pulse'], values=zero[()], unit=unit)
        pulses.append(times.to(unit='ns', dtype='int64').values)
        weights.append(np.diff(index[()].astype(np.int64), append=counts[bank]))
    ns = np.concatenate(pulses)
    seconds = (ns - ns.min()) / 1e9 if ns.size else ns.astype(np.float64)
    # One pulse, or none, spans no time: the bins then span a second.
    end = float(seconds.max(initial=0.0)) or 1.0
    values, edges = np.histogram(
        seconds,
        # Bins narrower than a pulse period would alternate between 0 and 1 pulse.
        bins=min(TIME_BINS, max(np.unique(ns).size, 1)),
        range=(0.0, end),
        weights=np.concatenate(weights).astype(np.float64),
    )
    return sc.DataArray(
        sc.array(dims=['time'], values=values, unit='counts'),
        coords={'time': sc.array(dims=['time'], values=edges, unit='s')},
    )


def _run_info(entry: h5py.Group) -> RunInfo:
    """
    What ``entry`` of a raw ESS file states about the run. A field that it cannot
    state is None: the summary never fails for its info.
    """
    carriage = _log(entry, 'instrument/detector_carriage/value/value')
    temperature = _log(entry, 'sample/temperature/value')
    return RunInfo(
        start_time=_time(entry, 'start_time'),
        end_time=_time(entry, 'end_time'),
        carriage_position=None if carriage is None else carriage[-1],
        temperature_min=None if temperature is None else temperature.min(),
        temperature_max=None if temperature is None else temperature.max(),
    )


def _text(entry: h5py.Group, path: str) -> str | None:
    data = entry.get(path)
    if not isinstance(data, h5py.Dataset) or data.shape != ():
        return None
    value = data[()]
    return value.decode(errors='replace') if isinstance(value, bytes) else str(value)


def _time(entry: h5py.Group, path: str) -> sc.Variable | None:
    """A time in ISO 8601, such as ``2026-11-16T07:00:47.952Z``, in UTC."""
    if (text := _text(entry, path)) is None:
        return None
    try:
        # numpy reads no time zone, and ESS files state UTC.
        time = np.datetime64(text.removesuffix('Z'), 'ns')
    except ValueError:
        return None
    return None if np.isnat(time) else sc.scalar(time)


def _log(entry: h5py.Group, path: str) -> sc.Variable | None:
    """
    The numbers that a log holds, but NaN, None if it holds none or its unit is
    none that scipp knows.
    """
    data = entry.get(path)
    if not isinstance(data, h5py.Dataset) or data.ndim != 1:
        return None
    if data.dtype.kind not in 'iuf':
        return None
    values = data[()]
    values = values[~np.isnan(values)]
    if not values.size:
        return None
    units = data.attrs.get('units')
    unit = units.decode() if isinstance(units, bytes) else units
    try:
        return sc.array(dims=['time'], values=values, unit=unit)
    except (sc.UnitError, TypeError):
        return None


def summarize_run(params: RunSummaryParams) -> RunSummaryOutputs:
    """
    Returns what the file states about the run, the events of each bank
    ``loki_detector_<n>`` of the run, and the events of all banks over the run.

    Raises
    ------
    ValueError
        If the file has no bank with a dataset of its events.
    """
    path = 'entry/instrument'
    with open_nexus_file(params.run) as f:
        entry = f.underlying.get('entry')
        info = _run_info(entry) if isinstance(entry, h5py.Group) else RunInfo()
        instrument = f.underlying.get(path)
        banks = _events_of_banks(instrument) if instrument is not None else {}
        counts = {b: n for b, e in banks.items() if (n := _event_count(e)) is not None}
        if not counts:
            raise ValueError(
                f'{params.run.name} has no detector bank with events: no '
                f'{path}/loki_detector_<n> with a group of class NXevent_data, or '
                'detector_events, that holds event_id or event_time_offset'
            )
        by_time = _events_by_time({b: banks[b] for b in counts}, counts)
    by_bank = sc.DataArray(
        sc.array(
            dims=['bank'], values=list(counts.values()), unit='counts', dtype='float64'
        ),
        coords={'bank': sc.array(dims=['bank'], values=list(counts), unit=None)},
    )
    return RunSummaryOutputs(info=info, events_by_bank=by_bank, events_by_time=by_time)


beam_centre_binding = function_binding(BEAM_CENTRE, find_beam_centre)
bank_histogram_binding = function_binding(BANK_HISTOGRAM, histogram_bank)
run_summary_binding = function_binding(RUN_SUMMARY, summarize_run)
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
combined_iofq_binding = PipelineBinding(
    COMBINED_IOFQ,
    _combined_iofq_pipeline,
    keys={**iofq_binding.keys, 'run': (SampleRunFiles,)},
    make_cut=_iofq_over_banks,
)

BINDINGS = [
    beam_centre_binding,
    iofq_binding,
    combined_iofq_binding,
    subtract_binding,
    bank_histogram_binding,
    run_summary_binding,
]
