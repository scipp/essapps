# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The views of the records of LoKI's specs, :data:`VIEWS`, for the batch page
(``ess.batch.App(views=VIEWS)``) and the app of ``ess.apps.panel``
(``App(client, views=VIEWS)``).

A view returns scipp data and its kind (:mod:`ess.apps.plotting`), so it needs no
plot library. ``ess.apps.panel.figures.figure`` draws one in a notebook.
"""

import scipp as sc

from ess.apps.plotting import Curve, Curves, Image, Marker, Values, View, Views, fields

from .specs import (
    BANK_HISTOGRAM,
    BEAM_CENTRE,
    COMBINED_IOFQ,
    IOFQ,
    RUN_SUMMARY,
    SUBTRACT,
    BankHistogramOutputs,
    BeamCentreOutputs,
    IofQOutputs,
    RunSummaryOutputs,
    SubtractOutputs,
)


def iofq(outputs: IofQOutputs | SubtractOutputs) -> Curve:
    return Curve(outputs.iofq.intensity, quantity='I(Q)', xscale='log', yscale='log')


def iofq_by_band(outputs: IofQOutputs) -> Curves:
    """I(Q) of each wavelength band, labelled by the wavelength range of the band."""
    bands = outputs.iofq_bands
    if bands is None:
        raise ValueError(
            'this I(Q) was reduced without wavelength bands; set wavelength_bands '
            'and reduce it again'
        )
    ranges = bands.coords['wavelength']
    return Curves(
        {
            f'{start:g}-{stop:g} {ranges.unit}': bands['band', i]
            for i, (start, stop) in enumerate(ranges.values)
        },
        quantity='I(Q)',
        xscale='log',
        yscale='log',
    )


def transmission(outputs: IofQOutputs) -> Curve:
    return Curve(outputs.transmission_fraction, quantity='Transmission')


def counts(outputs: BankHistogramOutputs) -> Curve:
    return Curve(outputs.histogram, quantity='Counts')


def events_by_bank(outputs: RunSummaryOutputs) -> Curve:
    return Curve(outputs.events_by_bank, quantity='Events')


def events_by_time(outputs: RunSummaryOutputs) -> Curve:
    by_time = outputs.events_by_time
    if by_time is None:
        raise ValueError(
            'the file of this run does not state the time of each pulse of a '
            'bank: event_index or event_time_zero is missing, or they differ in '
            'length'
        )
    return Curve(by_time, quantity='Events')


def centre_on_image(outputs: BeamCentreOutputs) -> Image:
    """The image of the bank that the centre was found from, and the centre."""
    centre = outputs.centre
    marker = Marker(
        sc.scalar(centre.x, unit='m'),
        sc.scalar(centre.y, unit='m'),
        label=f'Centre: x = {centre.x:.4f} m, y = {centre.y:.4f} m',
    )
    return Image(outputs.image, quantity='Counts', markers=[marker], scale='log')


_IOFQ = View(title='I(Q)', function=iofq, returns=Curve)
_IOFQ_VIEWS = [
    _IOFQ,
    View(title='I(Q) by band', function=iofq_by_band, returns=Curves),
    View(title='Transmission', function=transmission, returns=Curve),
]

VIEWS: Views = {
    IOFQ.name: _IOFQ_VIEWS,
    COMBINED_IOFQ.name: _IOFQ_VIEWS,
    SUBTRACT.name: [_IOFQ],
    RUN_SUMMARY.name: [
        View(title='Events by bank', function=events_by_bank, returns=Curve),
        View(title='Events over the run', function=events_by_time, returns=Curve),
        View(title='Run info', function=fields('info'), returns=Values),
    ],
    BANK_HISTOGRAM.name: [View(title='Counts', function=counts, returns=Curve)],
    BEAM_CENTRE.name: [
        View(title='Centre on image', function=centre_on_image, returns=Image)
    ],
}
"""The views of the records of LoKI's specs, by spec name."""
