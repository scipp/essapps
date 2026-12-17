# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The specs of LoKI's reductions.

A reduction is a chain of records. A person may inspect each before submitting the
next::

    centre = client.submit(BEAM_CENTRE, params={'run': file(run=29868)})
    can = client.submit(IOFQ, params={'run': file(run=29871),
                                      'beam_centre': centre.ref('centre'), ...})
    sample = client.submit(IOFQ, params={'run': file(run=29869), ...})
    iofq = client.submit(SUBTRACT, params={'sample': sample.ref('iofq'),
                                           'background': can.ref('iofq')})

A value that can serve several samples has a spec of its own. One beam centre can
serve the samples of a sample changer, while a more invasive change of sample needs
its own.

No spec accepts pixel masks: I(Q) and the beam centre use every pixel.

I(Q) is that of one run, a sample or a can. Combined I(Q) is that of several runs
of one sample or can, read as one run, with the outputs of I(Q). A scientist
combines the runs whose I(Q) looked good. The runs are not a table of the spec:
they are one measurement in several files.

The subtraction is a spec of its own, of two records of I(Q) or combined I(Q), so
the can is reduced once for all its samples. Its binding rejects a can whose Q
bins or wavelength range differ from those of the sample. It does not compare the
beam centre, the banks, or the number of wavelength bins. Its output is a
:class:`SubtractedIofQ`, not an :class:`IofQ`, so that it is not offered as the
sample or the can of another subtraction.

I(Q) is one curve over the banks that its request lists, so a request has the same
shape for one bank or nine. The I(Q) of each bank alone is a record per bank.

I(Q) in wavelength bands is a check: where the curves of the bands do not overlap,
a correction such as the direct beam or the transmission may be wrong. A request with
``wavelength_bands`` gets the output ``iofq_bands`` next to ``iofq``, which stays
the I(Q) of the whole wavelength range. The subtraction and the NXcanSAS file use
``iofq`` only.
"""

from pathlib import Path
from typing import Annotated, Literal, get_args

import scipp as sc
from pydantic import AfterValidator, BaseModel, Field

from ess.spec import (
    EmptyBeamRunFile,
    File,
    Referenced,
    RunFile,
    TransmissionRunFile,
    WorkflowSpec,
)
from ess.spec.parameters import QEdges, WavelengthEdges
from ess.spec.scipp_types import ScalarVariable

DirectBeamFile = Annotated[Path, File(kind='calibration', role='direct_beam')]
"""The type of a file field for the direct-beam functions of the banks."""

BankName = Literal[
    'loki_detector_0',
    'loki_detector_1',
    'loki_detector_2',
    'loki_detector_3',
    'loki_detector_4',
    'loki_detector_5',
    'loki_detector_6',
    'loki_detector_7',
    'loki_detector_8',
]
"""The name of a detector bank, as in LoKI's NeXus files."""

BANKS: tuple[BankName, ...] = get_args(BankName)
"""The banks of LoKI's detector, in order."""

BEAM_CENTRE_BANK: BankName = 'loki_detector_0'
"""The bank that the beam centre is found from: the rear bank, the only one that
the beam axis passes through."""


class BeamCentre(BaseModel):
    """
    A point on the beam relative to the sample. Only its direction matters.

    ``z`` is the distance from the sample to the plane in which ``x`` and ``y`` were
    determined. The same direction is a smaller offset on a bank closer to the
    sample. ``x=0, y=0, z=1`` applies no correction.
    """

    x: float = Field(description='Horizontal offset from the sample, in m.')
    y: float = Field(description='Vertical offset from the sample, in m.')
    z: float = Field(gt=0, description='Distance from the sample along the beam, in m.')


class Corrections(BaseModel):
    """How a reduction treats gravity and uncertainties."""

    gravity: bool = Field(
        default=True, description='Correct for the fall of neutrons in gravity.'
    )
    uncertainties: Literal['upper_bound', 'drop'] = Field(
        default='upper_bound',
        description='How to treat the variances of the normalization when they are '
        'broadcast over pixels and wavelengths.',
    )


class IofQ(BaseModel, arbitrary_types_allowed=True):
    """
    I(Q) of a run, with the title and run number of the run's file. Of combined
    runs, the title of the first and the run number of each, such as
    ``'60337, 60339'``. An NXcanSAS file holds both, and its writer has only the
    outputs.
    """

    intensity: sc.DataArray
    title: str | None
    run: str | None


class SubtractedIofQ(BaseModel, arbitrary_types_allowed=True):
    """
    I(Q) of a sample run minus that of its can, with the title and run number of
    the sample's file and the run number of the can's.
    """

    intensity: sc.DataArray
    title: str | None
    run: str | None
    background_run: str | None = Field(
        description="The run number of the can, None if the can's file states none."
    )


class BankHistogramParams(BaseModel):
    run: RunFile = Field(description='The run whose events to count.')
    bank: int = Field(
        default=0, ge=0, le=8, description='The detector bank, loki_detector_<bank>.'
    )
    bins: int = Field(default=200, gt=0, description='The number of bins.')


class BankHistogramOutputs(BaseModel, arbitrary_types_allowed=True):
    histogram: sc.DataArray


BANK_HISTOGRAM = WorkflowSpec(
    name='loki-bank-histogram',
    version=1,
    title='Bank histogram',
    description='The events of one detector bank of a run, counted by their time '
    'of arrival in the pulse (event_time_offset). A stand-in that reads a raw '
    'file of ESS directly, with no reduction and no geometry.',
    params=BankHistogramParams,
    outputs=BankHistogramOutputs,
)


class RunSummaryParams(BaseModel):
    run: RunFile = Field(description='The run to summarize.')


class RunInfo(BaseModel, arbitrary_types_allowed=True):
    """
    What the file of a run states about it, as the data acquisition wrote it. A
    field is None if the file lacks it or cannot state it.
    """

    start_time: ScalarVariable | None = Field(default=None, title='Start time')
    end_time: ScalarVariable | None = Field(default=None, title='End time')
    carriage_position: ScalarVariable | None = Field(
        default=None,
        title='Detector carriage',
        description='The last position of the detector carriage that the log of '
        'the run holds.',
    )
    temperature_min: ScalarVariable | None = Field(
        default=None,
        title='Sample temperature min',
        description='The lowest of the values that the log of the temperature of '
        'the sample holds, which include the value at the start of the run.',
    )
    temperature_max: ScalarVariable | None = Field(
        default=None,
        title='Sample temperature max',
        description='The highest of the values that the log of the temperature of '
        'the sample holds, which include the value at the start of the run.',
    )


class RunSummaryOutputs(BaseModel, arbitrary_types_allowed=True):
    info: RunInfo = Field(description='What the file states about the run.')
    events_by_bank: sc.DataArray = Field(
        description='The number of events of each detector bank, over bank.'
    )
    events_by_time: sc.DataArray | None = Field(
        default=None,
        description='The events of all banks by the time of their pulse, in '
        'seconds since the first pulse. None if a bank lacks event_index or '
        'event_time_zero.',
    )


RUN_SUMMARY = WorkflowSpec(
    name='loki-run-summary',
    version=2,
    title='Run summary',
    description='What the file states about a run, such as its start time and '
    'the temperature of the sample, the events of each detector bank, and the '
    'events over the run. The events are counted from the sizes and pulse indices '
    'of the events in the file, without loading the events. The events over the '
    'run are missing for a file whose banks lack the index of the events of each '
    'pulse.',
    params=RunSummaryParams,
    outputs=RunSummaryOutputs,
)


class BeamCentreParams(BaseModel):
    run: RunFile = Field(description='The run to find the beam centre from.')


class BeamCentreOutputs(BaseModel, arbitrary_types_allowed=True):
    centre: BeamCentre
    image: sc.DataArray = Field(
        description=f'The counts of the run on the plane of {BEAM_CENTRE_BANK}, over '
        '(y, x), which the centre was found from.'
    )


BEAM_CENTRE = WorkflowSpec(
    name='loki-beam-centre',
    version=3,
    title='Beam centre',
    description='The beam centre, from the centre of mass of the counts of a run '
    f'on the rear bank, {BEAM_CENTRE_BANK}.',
    params=BeamCentreParams,
    outputs=BeamCentreOutputs,
)


def _distinct_in_bank_order(banks: list[BankName]) -> list[BankName]:
    if repeated := sorted({b for b in banks if banks.count(b) > 1}):
        raise ValueError(f'{", ".join(repeated)} given more than once; give each once')
    return sorted(banks, key=BANKS.index)


def _distinct_runs(runs: list[Path]) -> list[Path]:
    if repeated := sorted({r.name for r in runs if runs.count(r) > 1}):
        raise ValueError(f'{", ".join(repeated)} given more than once; give each once')
    return runs


class _IofQParamsBase(BaseModel):
    # Declared here so that run is the first field of each subclass, which
    # narrows its type.
    run: RunFile | list[RunFile]
    transmission: TransmissionRunFile = Field(
        description='The transmission run of the same sample or can.'
    )
    empty_beam: EmptyBeamRunFile = Field(description='The empty-beam run.')
    direct_beam: DirectBeamFile | None = Field(
        description='The direct-beam function of each bank, in one file. None '
        'assumes a detector efficiency that does not depend on wavelength.'
    )
    beam_centre: BeamCentre | Referenced[BeamCentre] = Field(
        description='The beam centre, typed in or found by a beam-centre record.'
    )
    wavelength: WavelengthEdges = Field(description='Bin edges in wavelength.')
    wavelength_bands: int | None = Field(
        default=None,
        ge=2,
        description='The number of wavelength bands to compute I(Q) of as well, '
        'from 2 to wavelength.num_bins. A band holds consecutive wavelength bins, '
        'as equal in number as can be. None computes no bands.',
    )
    q: QEdges = Field(description='Bin edges in Q.')
    corrections: Corrections = Field(default_factory=Corrections)
    banks: Annotated[list[BankName], AfterValidator(_distinct_in_bank_order)] = Field(
        default=list(BANKS),
        min_length=1,
        description='The banks whose counts are summed into the one I(Q), each once. '
        'Kept in bank order, whatever order they are given.',
    )


class IofQParams(_IofQParamsBase):
    run: RunFile = Field(
        description='The run whose I(Q) to compute: a sample or a can.'
    )


class CombinedIofQParams(_IofQParamsBase):
    run: Annotated[list[RunFile], AfterValidator(_distinct_runs)] = Field(
        min_length=1,
        description='The runs of one sample or can, read as one run, each once.',
    )


class IofQOutputs(BaseModel, arbitrary_types_allowed=True):
    iofq: IofQ
    transmission_fraction: sc.DataArray = Field(
        description='The transmission fraction of the run, by wavelength.'
    )
    iofq_bands: sc.DataArray | None = Field(
        default=None,
        description='I(Q) of each wavelength band, over (band, Q), with the start '
        'and stop of each band as the coordinate wavelength, over (band, '
        'wavelength). None without wavelength_bands.',
    )


IOFQ = WorkflowSpec(
    name='loki-iofq',
    version=6,
    title='I(Q)',
    description='I(Q) of one run, a sample or a can, over the banks given. '
    'loki-subtract subtracts the I(Q) of a can from that of a sample.',
    params=IofQParams,
    outputs=IofQOutputs,
)

COMBINED_IOFQ = WorkflowSpec(
    name='loki-iofq-combined',
    version=1,
    title='Combined I(Q)',
    description='I(Q) of several runs of one sample or can, read as one run, over '
    'the banks given. With one run, the I(Q) of loki-iofq. loki-subtract accepts '
    'it as the sample or the can.',
    params=CombinedIofQParams,
    outputs=IofQOutputs,
)


class SubtractParams(BaseModel):
    sample: Referenced[IofQ] = Field(
        description='The I(Q) of the sample, of loki-iofq or loki-iofq-combined.'
    )
    background: Referenced[IofQ] = Field(
        description='The I(Q) of the can, of loki-iofq or loki-iofq-combined, with '
        'the same Q bins and wavelength range as the sample.'
    )


class SubtractOutputs(BaseModel):
    iofq: SubtractedIofQ


SUBTRACT = WorkflowSpec(
    name='loki-subtract',
    version=2,
    title='Subtract background',
    description='The I(Q) of a sample minus the I(Q) of a can, two records of I(Q).',
    params=SubtractParams,
    outputs=SubtractOutputs,
)
