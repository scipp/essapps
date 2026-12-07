# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The specs of LoKI's reductions.

A reduction is a chain of records. A person may inspect each before submitting the
next::

    detector = client.submit(CALIBRATED_DETECTOR, params={'run': file(run=29868)})
    masks = client.submit(MASKS, params={'detector': detector.ref('detector'),
                                         'mask_files': [file(path=mask_file)]})
    centre = client.submit(BEAM_CENTRE, params={'detector': detector.ref('detector'),
                                                'masks': masks.ref('masks')})
    can = client.submit(IOFQ, params={'run': file(run=29871),
                                      'masks': masks.ref('masks'),
                                      'beam_centre': centre.ref('centre'), ...})
    sample = client.submit(IOFQ, params={'run': file(run=29869), ...})
    iofq = client.submit(SUBTRACT, params={'sample': sample.ref('iofq'),
                                           'background': can.ref('iofq')})

The detector is loaded once. The specs that read it accept it by reference and
return only small outputs. So the request of such a record refers to the detector
its outputs come from, and a plot finds the detector there. These specs accept no
run file, which could differ from the detector. The detector holds all they need.

A value that can serve several samples has a spec of its own. The masks hold for an
experiment. One beam centre can serve the samples of a sample changer, while a more
invasive change of sample needs its own.

I(Q) is that of one run, a sample or a can. The subtraction is a spec of its own,
of two records of I(Q), so the can is reduced once for all its samples. Its binding
rejects a can whose Q bins or wavelength range differ from those of the sample. It
does not compare the masks, the beam centre, the banks, or the number of wavelength
bins. Its output is a :class:`SubtractedIofQ`, not an :class:`IofQ`, so that it is
not offered as the sample or the can of another subtraction.

The detector, the masks, and I(Q) hold all banks of the detector, so a request has
the same shape for one bank or nine. I(Q) is one curve over the banks that its
request lists. The I(Q) of each bank alone is a record per bank.

I(Q) in wavelength bands is a check: where the curves of the bands do not overlap,
a correction such as the direct beam or the transmission may be wrong. A request with
``wavelength_bands`` gets the output ``iofq_bands`` next to ``iofq``, which stays
the I(Q) of the whole wavelength range. The subtraction and the NXcanSAS file use
``iofq`` only.
"""

from pathlib import Path
from typing import Annotated, Literal, Self, get_args

import scipp as sc
from pydantic import AfterValidator, BaseModel, Field, model_validator

from ess.spec import (
    EmptyBeamRunFile,
    File,
    MaskFile,
    Referenced,
    RunFile,
    TransmissionRunFile,
    WorkflowSpec,
)
from ess.spec.parameters import QEdges, WavelengthEdges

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


class PixelMasks(BaseModel, arbitrary_types_allowed=True):
    """
    Which pixels to leave out: by bank, then by the name of each mask, a bool over
    some or all of the bank's dims, such as ``tube``.

    Every bank of the detector has an entry, ``{}`` for a bank without masks.
    """

    masks: dict[str, dict[str, sc.Variable]]


class DetectorImage(BaseModel, arbitrary_types_allowed=True):
    """
    The counts per pixel of one run, by bank, and the positions of its sample and
    source.

    Each bank has dims of its own, such as ``layer``, ``tube``, ``straw`` and
    ``pixel``, and each pixel's ``position`` and ``detector_number``. The positions
    are those in the file, without beam-centre correction.
    """

    banks: dict[str, sc.DataArray]
    sample_position: sc.Variable
    source_position: sc.Variable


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
    I(Q) of a run, with the title and run number of the run's file. An NXcanSAS file
    holds both, and its writer has only the outputs.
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


class CalibratedDetectorParams(BaseModel):
    run: RunFile = Field(description='The run to load the detector of.')


class CalibratedDetectorOutputs(BaseModel):
    detector: DetectorImage


CALIBRATED_DETECTOR = WorkflowSpec(
    name='loki-calibrated-detector',
    version=2,
    title='Calibrated detector',
    description='The counts per pixel of a run, by bank, with the position of each '
    'pixel.',
    params=CalibratedDetectorParams,
    outputs=CalibratedDetectorOutputs,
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


class MasksParams(BaseModel):
    detector: Referenced[DetectorImage] = Field(
        description='The detector whose pixels the masks hold.'
    )
    mask_files: list[MaskFile] = Field(
        description='The files of the masks. Without any, no pixel is left out.'
    )


class MasksOutputs(BaseModel):
    masks: PixelMasks


MASKS = WorkflowSpec(
    name='loki-masks',
    version=2,
    title='Pixel masks',
    description='Pixel masks from mask files.',
    params=MasksParams,
    outputs=MasksOutputs,
)


class BeamCentreParams(BaseModel):
    detector: Referenced[DetectorImage] = Field(
        description='The detector to find the beam centre from.'
    )
    masks: Referenced[PixelMasks] = Field(description='The pixels to leave out.')


class BeamCentreOutputs(BaseModel):
    centre: BeamCentre


BEAM_CENTRE = WorkflowSpec(
    name='loki-beam-centre',
    version=2,
    title='Beam centre',
    description='The beam centre, from the centre of mass of the counts of a run '
    f'on the rear bank, {BEAM_CENTRE_BANK}.',
    params=BeamCentreParams,
    outputs=BeamCentreOutputs,
)


class AngleRange(BaseModel):
    """The pixels whose angle to the beam, seen from the sample, is in [start, stop)."""

    start: float = Field(ge=0, description='The lower limit, in degrees.')
    stop: float = Field(le=180, description='The upper limit, in degrees.')

    @model_validator(mode='after')
    def _stop_follows_start(self) -> Self:
        if self.stop <= self.start:
            raise ValueError(f'stop {self.stop} must exceed start {self.start}')
        return self


class CreateMaskParams(BaseModel):
    detector: Referenced[DetectorImage] = Field(
        description='The detector whose pixels the mask holds.'
    )
    beam_centre: BeamCentre | Referenced[BeamCentre] = Field(
        description='The beam centre, typed in or found by a beam-centre record.'
    )
    base: Referenced[PixelMasks] | None = Field(
        description='The masks to add to. None starts without any.'
    )
    shapes: list[AngleRange] = Field(
        min_length=1, description='The pixels to leave out, any of these.'
    )


CREATE_MASK = WorkflowSpec(
    name='loki-create-mask',
    version=2,
    title='Create mask',
    description='A pixel mask of the angle ranges given, on every bank, added to '
    'other masks.',
    params=CreateMaskParams,
    outputs=MasksOutputs,
)


def _distinct_in_bank_order(banks: list[BankName]) -> list[BankName]:
    if repeated := sorted({b for b in banks if banks.count(b) > 1}):
        raise ValueError(f'{", ".join(repeated)} given more than once; give each once')
    return sorted(banks, key=BANKS.index)


class IofQParams(BaseModel):
    run: RunFile = Field(
        description='The run whose I(Q) to compute: a sample or a can.'
    )
    transmission: TransmissionRunFile = Field(
        description='The transmission run of the same sample or can.'
    )
    empty_beam: EmptyBeamRunFile = Field(description='The empty-beam run.')
    direct_beam: DirectBeamFile | None = Field(
        description='The direct-beam function of each bank, in one file. None '
        'assumes a detector efficiency that does not depend on wavelength.'
    )
    masks: Referenced[PixelMasks] = Field(description='The pixels to leave out.')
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
    version=5,
    title='I(Q)',
    description='I(Q) of one run, a sample or a can, over the banks given. '
    'loki-subtract subtracts the I(Q) of a can from that of a sample.',
    params=IofQParams,
    outputs=IofQOutputs,
)


class SubtractParams(BaseModel):
    sample: Referenced[IofQ] = Field(
        description='The I(Q) of the sample, of loki-iofq.'
    )
    background: Referenced[IofQ] = Field(
        description='The I(Q) of the can, of loki-iofq, with the same Q bins and '
        'wavelength range as the sample.'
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
