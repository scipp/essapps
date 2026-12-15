# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The kinds of :mod:`ess.apps.plotting` as figures of plopp, which the app shows
for the views of a record. A :class:`~ess.apps.plotting.Table` is no figure:
the app shows it as a table. A notebook draws a view as the app does, and shows
the figure that a cell returns::

    figure(evaluate(view, client, record, spec.outputs))
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Protocol, assert_never

import plopp as pp
import scipp as sc
from matplotlib import patheffects
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from ess.apps.plotting import Curve, Curves, Image, Images, Kind, Table

COLUMNS = 3
"""The number of images of :class:`~ess.apps.plotting.Images` in a row."""


class Drawn(Protocol):
    """A figure of plopp, one or tiled, which a notebook shows."""

    @property
    def fig(self) -> Figure:
        """The figure of matplotlib, which the app shows."""


def figure(shown: Kind) -> Drawn:
    """
    The figure of ``shown``.

    A :class:`~ess.apps.plotting.Curve` is a line, and
    :class:`~ess.apps.plotting.Curves` a line per label, named in a legend. The
    axes have the scales stated, and the quantity labels the values.

    An :class:`~ess.apps.plotting.Image` is drawn on the colour scale stated,
    with the quantity on the colour bar, and a cross at each marker, named in a
    legend. If both coordinates have one unit, both axes have one scale.
    :class:`~ess.apps.plotting.Images` are an image per label in one
    figure, :data:`COLUMNS` in a row, each titled by its label. A marker label
    has one colour in all images.

    Raises ``ValueError`` for a curve that is not 1-D, an image that is not 2-D,
    and no curves or images, and ``TypeError`` for a ``Table``.
    """
    match shown:
        case Curve() | Curves():
            return _lines(shown)
        case Image():
            drawn = _image(shown)
            _mark(drawn.ax, shown, _marker_colors([shown]))
            return drawn
        case Images():
            return _tiled(shown.images)
        case Table():
            raise TypeError(
                'a Table is no figure: ess.apps.plotting.table_texts gives its text'
            )
    assert_never(shown)


def _label(quantity: str, unit: sc.Unit | None) -> str:
    """``quantity`` with ``unit``, which a dimensionless value omits."""
    if unit in (None, sc.units.dimensionless):
        return quantity
    return f'{quantity} [{unit}]'


def _lines(shown: Curve | Curves) -> Drawn:
    curves = [shown.data] if isinstance(shown, Curve) else list(shown.curves.values())
    if not curves:
        raise ValueError('no curves to draw')
    if any(curve.ndim != 1 for curve in curves):
        raise ValueError('only 1-D curves are drawn')
    return pp.plot(
        shown.data if isinstance(shown, Curve) else dict(shown.curves),
        logx=shown.xscale == 'log',
        logy=shown.yscale == 'log',
        ylabel=_label(shown.quantity, curves[0].unit),
        legend=isinstance(shown, Curves),
    )


def _image(image: Image, title: str | None = None) -> Any:
    data = image.data
    if data.ndim != 2:
        raise ValueError('only a 2-D image is drawn')
    units = [data.coords[dim].unit if dim in data.coords else None for dim in data.dims]
    return pp.plot(
        data,
        norm=image.scale,
        aspect='equal' if units[0] is not None and units[0] == units[1] else 'auto',
        clabel=_label(image.quantity, data.unit),
        title=title,
    )


def _marker_colors(images: list[Image]) -> dict[str, str]:
    """A colour of the cycle of matplotlib per marker label, in order of labels."""
    labels = dict.fromkeys(m.label for image in images for m in image.markers)
    return {label: f'C{i}' for i, label in enumerate(labels)}


def _mark(axes: Axes, image: Image, colors: Mapping[str, str]) -> None:
    """Draws a cross at each marker of ``image``, and a legend of their labels."""
    if not image.markers:
        return
    ydim, xdim = image.data.dims
    x, y = image.data.coords[xdim], image.data.coords[ydim]
    for marker in image.markers:
        axes.plot(
            marker.x.to(unit=x.unit, dtype='float64').value,
            marker.y.to(unit=y.unit, dtype='float64').value,
            marker='+',
            markersize=20,
            markeredgewidth=2,
            color=colors[marker.label],
            label=marker.label or '_nolegend_',
            # visible on any colour of the image
            path_effects=[patheffects.withStroke(linewidth=4, foreground='white')],
        )
    if any(marker.label for marker in image.markers):
        axes.legend()


def _tiled(images: Mapping[str, Image]) -> Drawn:
    if not images:
        raise ValueError('no images to draw')
    columns = min(len(images), COLUMNS)
    tiled = pp.tiled(math.ceil(len(images) / columns), columns)
    colors = _marker_colors(list(images.values()))
    for i, (label, image) in enumerate(images.items()):
        at = divmod(i, columns)
        # The tile is a copy of the figure, so the markers go on the tile.
        tiled[at] = _image(image, title=label)
        _mark(tiled[at].ax, image, colors)
    return tiled
