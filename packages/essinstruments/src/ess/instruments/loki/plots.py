# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The plots of LoKI's specs, for ``ess.apps.panel.App(plots=PLOTS)``.

Each plot is a function of a record's outputs and of what its request referenced,
and returns a plopp figure, or a tiled figure of one per bank. The plots need
plopp but not Panel, so that a notebook can draw them too.
"""

import math
from collections.abc import Mapping
from typing import Any

import plopp as pp
import scipp as sc
from plopp.core.typing import FigureLike as Figure

from ess.apps import SpecId
from ess.apps.plotting import Plot

from .specs import (
    BEAM_CENTRE,
    BEAM_CENTRE_BANK,
    CALIBRATED_DETECTOR,
    CREATE_MASK,
    IOFQ,
    MASKS,
    SUBTRACT,
    BeamCentreOutputs,
    CalibratedDetectorOutputs,
    DetectorImage,
    IofQOutputs,
    MasksOutputs,
    PixelMasks,
    SubtractedIofQ,
    SubtractOutputs,
)


def on_detector(image: sc.DataArray) -> sc.DataArray:
    """The counts of one bank by the position of each pixel on the bank's plane."""
    pixels = image.flatten(to='id')
    # hist needs contiguous coordinates, and a field is a view with strides.
    pixels.coords['x'] = pixels.coords['position'].fields.x.copy()
    pixels.coords['y'] = pixels.coords['position'].fields.y.copy()
    others = [c for c in pixels.coords if c not in ('x', 'y')]
    return pixels.drop_coords(others).hist(y=128, x=128)


def banks_on_detector(banks: Mapping[str, sc.DataArray], title: str) -> Any:
    """
    A tiled figure of the counts of each bank on its own plane, three banks in a row.

    One image of all banks would mix banks at different distances from the sample.
    """
    tiled = pp.tiled(math.ceil(len(banks) / 3), 3)
    for i, (bank, counts) in enumerate(banks.items()):
        tiled[divmod(i, 3)] = pp.plot(on_detector(counts), norm='log', title=bank)
    tiled.fig.suptitle(title)
    return tiled


def masked(detector: DetectorImage, masks: PixelMasks) -> dict[str, sc.DataArray]:
    """The counts of each bank of ``detector``, with the masks of that bank."""
    return {
        bank: counts.assign_masks(masks.masks[bank])
        for bank, counts in detector.banks.items()
    }


def detector_image(outputs: CalibratedDetectorOutputs) -> Any:
    """The counts of every pixel."""
    return banks_on_detector(outputs.detector.banks, 'All pixels')


def masks_on_image(outputs: MasksOutputs, detector: DetectorImage) -> Any:
    """The detector image without the masked pixels, which are left blank."""
    return banks_on_detector(
        masked(detector, outputs.masks), 'Without the masked pixels'
    )


def centre_on_image(
    outputs: BeamCentreOutputs, detector: DetectorImage, masks: PixelMasks
) -> Figure:
    """
    The image of the bank that the centre was found from, with a red cross at the
    centre. The cross holds in that bank's plane only.
    """
    centre = outputs.centre
    bank = BEAM_CENTRE_BANK
    figure = pp.plot(
        on_detector(detector.banks[bank].assign_masks(masks.masks[bank])),
        norm='log',
        title=f'Beam centre on {bank}: x = {centre.x:.4f} m, y = {centre.y:.4f} m',
    )
    figure.ax.plot(centre.x, centre.y, marker='+', color='red', markersize=20, mew=2)
    return figure


def iofq_curve(outputs: IofQOutputs | SubtractOutputs) -> Figure:
    """I(Q), on a logarithmic axis."""
    iofq = outputs.iofq
    title = (
        f'I(Q) minus run {iofq.background_run}'
        if isinstance(iofq, SubtractedIofQ)
        else 'I(Q)'
    )
    return pp.plot(iofq.intensity, norm='log', title=title)


def transmission_curve(outputs: IofQOutputs) -> Figure:
    """The transmission fraction of the run, by wavelength."""
    return pp.plot(outputs.transmission_fraction, title='Transmission')


_MASKS_ON_IMAGE = Plot(masks_on_image, inputs=('detector',))

PLOTS = {
    SpecId.of(CALIBRATED_DETECTOR): {'Detector image': Plot(detector_image)},
    SpecId.of(MASKS): {'Masks on image': _MASKS_ON_IMAGE},
    SpecId.of(CREATE_MASK): {'Masks on image': _MASKS_ON_IMAGE},
    SpecId.of(BEAM_CENTRE): {
        'Centre on image': Plot(centre_on_image, inputs=('detector', 'masks'))
    },
    SpecId.of(IOFQ): {
        'I(Q)': Plot(iofq_curve),
        'Transmission': Plot(transmission_curve),
    },
    SpecId.of(SUBTRACT): {'I(Q)': Plot(iofq_curve)},
}
