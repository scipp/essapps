# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The detector images that the plots (:mod:`.plots`) and the views of the batch
page (:mod:`.app`) draw. They need no plot library.
"""

import scipp as sc

from .specs import BEAM_CENTRE_BANK, DetectorImage, PixelMasks


def on_detector(image: sc.DataArray) -> sc.DataArray:
    """The counts of one bank by the position of each pixel on the bank's plane."""
    pixels = image.flatten(to='id')
    # hist needs contiguous coordinates, and a field is a view with strides.
    pixels.coords['x'] = pixels.coords['position'].fields.x.copy()
    pixels.coords['y'] = pixels.coords['position'].fields.y.copy()
    others = [c for c in pixels.coords if c not in ('x', 'y')]
    return pixels.drop_coords(others).hist(y=128, x=128)


def masked(detector: DetectorImage, masks: PixelMasks) -> dict[str, sc.DataArray]:
    """The counts of each bank of ``detector``, with the masks of that bank."""
    return {
        bank: counts.assign_masks(masks.masks[bank])
        for bank, counts in detector.banks.items()
    }


def centre_bank(detector: DetectorImage, masks: PixelMasks) -> sc.DataArray:
    """
    The counts of the bank that the beam centre is found from, on its plane,
    without the masked pixels.
    """
    bank = BEAM_CENTRE_BANK
    return on_detector(detector.banks[bank].assign_masks(masks.masks[bank]))
