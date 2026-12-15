# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The views of results (:class:`~ess.apps.plotting.View`) as a Plotly figure: a
``dict`` that Plotly.js draws as it is. So no Plotly package is needed in Python,
and an :class:`~ess.batch.App` with views needs no web server.

A :class:`~ess.apps.plotting.Table` is no figure: the tables of several rows
are one table of text (:func:`tabled`), which the page shows as HTML.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import scipp as sc

from ess.apps.plotting import (
    Curve,
    Curves,
    Image,
    Images,
    Kind,
    Scale,
    Table,
    table_texts,
)

PALETTE = (
    '#2f6fb3',
    '#d1495b',
    '#2e9d6c',
    '#e0902f',
    '#7a5bb5',
    '#1f9aa8',
    '#9c6b3f',
    '#c25a9c',
    '#5f6b7a',
    '#8aa832',
    '#b33f3f',
    '#3f5fb3',
)


def colors(indices: Sequence[int]) -> list[str]:
    """
    Distinct colours for the curves at ``indices`` in one figure: of the rows of
    the batch table, or of the labels of one row.

    A row has the colour of the palette at its index, the same in every figure.
    If an earlier row in ``indices`` has that colour, the row gets the first
    free colour. Beyond the palette, the hues step by the golden angle.
    """
    taken: list[str] = []
    for index in indices:
        own = PALETTE[index % len(PALETTE)]
        free = (c for c in itertools.chain(PALETTE, _hues()) if c not in taken)
        taken.append(own if own not in taken else next(free))
    return taken


def _hues() -> Iterator[str]:
    for i in itertools.count():
        yield f'hsl({(20 + 137.5 * i) % 360:.1f}, 60%, {38 + 14 * (i % 2)}%)'


@dataclass(frozen=True)
class Shown:
    """
    The view of the result of row ``key``, called ``name``, at ``index`` in the
    batch table.
    """

    key: str
    name: str
    index: int
    outdated: bool
    value: Kind


@dataclass(frozen=True)
class Trace:
    """A 1-D curve to draw, named ``name``, ``dashed`` if it is outdated."""

    name: str
    data: sc.DataArray
    color: str
    dashed: bool = False


@dataclass(frozen=True)
class TableColumn:
    """The column of the row ``key``, called ``name``, of a :class:`Tabled`."""

    key: str
    name: str
    outdated: bool


@dataclass(frozen=True)
class Tabled:
    """
    The tables of several rows as one: a column per row, and the text of each
    cell by label, a text per column.
    """

    columns: list[TableColumn]
    cells: dict[str, list[str]]


def tabled(shown: Sequence[Shown]) -> tuple[Tabled, dict[str, str]]:
    """
    The :class:`~ess.apps.plotting.Table` of each row ``shown`` as one table
    (:func:`~ess.apps.plotting.table_texts`), and the colour of each row, as
    of its curve (:func:`colors`).

    Raises ``ValueError`` if a view shown is not a ``Table``.
    """
    tables = [s.value for s in shown if isinstance(s.value, Table)]
    if len(tables) != len(shown):
        raise ValueError('only tables are tabled')
    columns = [TableColumn(s.key, s.name, s.outdated) for s in shown]
    hues = colors([s.index for s in shown])
    legend = {s.key: hue for s, hue in zip(shown, hues, strict=True)}
    return Tabled(columns, table_texts(tables)), legend


def drawn(shown: Sequence[Shown]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """
    The figures of the views ``shown``, and the colour of each name in the legend.

    :class:`~ess.apps.plotting.Curve` of several rows overlay in one figure
    (:func:`figure`): a curve per row in the colour of the row (:func:`colors`),
    named by the row key in the legend, on the scales of the first row's curve.
    Any other kind is drawn of one row: :class:`~ess.apps.plotting.Curves` as a
    figure with a curve per label, in the palette in order, named by label; an
    :class:`~ess.apps.plotting.Image` as a heatmap (:func:`heatmap`), and
    :class:`~ess.apps.plotting.Images` as a heatmap per image, in order, each
    with its label. The markers of the images are named by label, in the
    palette in order of their labels, so that a label has one colour.
    Raises ``ValueError`` for anything else, such as ``Curves`` of several rows,
    and for ``Images`` without an image.
    """
    curves = [s.value for s in shown if isinstance(s.value, Curve)]
    if curves and len(curves) == len(shown):
        hues = colors([s.index for s in shown])
        traces = [
            Trace(s.name, curve.data, hue, s.outdated)
            for s, curve, hue in zip(shown, curves, hues, strict=True)
        ]
        legend = {s.key: hue for s, hue in zip(shown, hues, strict=True)}
        first = curves[0]
        return [
            figure(
                traces,
                quantity=first.quantity,
                xscale=first.xscale,
                yscale=first.yscale,
            )
        ], legend
    match shown:
        case [Shown(value=Curves() as value, outdated=outdated)]:
            hues = colors(range(len(value.curves)))
            legend = dict(zip(value.curves, hues, strict=True))
            traces = [
                Trace(label, data, legend[label], outdated)
                for label, data in value.curves.items()
            ]
            return [
                figure(
                    traces,
                    quantity=value.quantity,
                    xscale=value.xscale,
                    yscale=value.yscale,
                )
            ], legend
        case [Shown(value=Image() as value)]:
            return _heatmaps({'': value})
        case [Shown(value=Images() as value)]:
            return _heatmaps(value.images)
    raise ValueError(
        'only a Curve of each row, or Curves, an Image or Images of one row, are drawn'
    )


def _heatmaps(
    images: Mapping[str, Image],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """A heatmap of each of ``images``, labelled by its key, and the legend."""
    if not images:
        raise ValueError('no images to draw')
    labels = dict.fromkeys(m.label for image in images.values() for m in image.markers)
    hues = dict(zip(labels, colors(range(len(labels))), strict=True))
    figures = [
        heatmap(image, [hues[m.label] for m in image.markers], label=label)
        for label, image in images.items()
    ]
    return figures, {label: hue for label, hue in hues.items() if label}


def _unit(var: sc.Variable) -> str:
    return '' if var.unit in (None, sc.units.dimensionless) else str(var.unit)


def _title(name: str, var: sc.Variable) -> dict[str, str]:
    unit = _unit(var)
    return {'text': f'{name} [{unit}]' if unit else name}


def _axis(
    var: sc.Variable, name: str, values: np.ndarray, scale: Scale
) -> dict[str, Any]:
    axis: dict[str, Any] = {
        'title': _title(name, var),
        'type': scale,
        'exponentformat': 'power' if scale == 'log' else 'e',
        'showline': True,
        'mirror': True,
        'ticks': 'outside',
    }
    if scale == 'linear':
        return axis
    positive = values[np.isfinite(values) & (values > 0)]
    if positive.size and np.log10(positive.max() / positive.min()) >= 1:
        # A label at each decade alone, none at 2 or 5 between.
        axis |= {'dtick': 1, 'minor': {'ticks': 'outside', 'ticklen': 3}}
    return axis


def _centres(coord: sc.Variable, size: int) -> np.ndarray:
    values = coord.values
    return (values[:-1] + values[1:]) / 2 if len(values) == size + 1 else values


def _listed(values: np.ndarray) -> list[float | None]:
    """``values`` for JSON, which has no NaN or infinity: ``None`` there."""
    return [float(v) if np.isfinite(v) else None for v in values]


def figure(
    curves: Sequence[Trace],
    *,
    quantity: str,
    xscale: Scale,
    yscale: Scale,
) -> dict[str, Any]:
    """
    A figure of 1-D ``curves`` on the axes of scale ``xscale`` and ``yscale``,
    which are the ``type`` of the axes, with error bars from their variances.

    ``quantity`` names the values. It is also ``layout.meta.quantity``, for the
    page's title. Bin edges are drawn at the bin centres. Raises ``ValueError``
    for no curves, a curve that is not 1-D, and curves that differ in dimension
    or unit.
    """
    if not curves:
        raise ValueError('no curves to draw')
    first = curves[0].data
    if any(c.data.ndim != 1 for c in curves):
        raise ValueError('only 1-D curves are drawn')
    dim = first.dim
    if any(c.data.dim != dim or c.data.unit != first.unit for c in curves):
        raise ValueError('the curves differ in their dimension or unit')
    x_unit, y_unit = _unit(first.coords[dim]), _unit(first.data)

    def hover(errors: bool) -> str:
        spread = ' ± %{customdata:.2g}' if errors else ''
        return (
            f'%{{fullData.name}}<br>{dim} = %{{x:.3g}} {x_unit}<br>'
            f'{quantity} = %{{y:.4g}}{spread} {y_unit}<extra></extra>'
        )

    traces = []
    for curve in curves:
        data = curve.data
        errors = np.sqrt(data.variances) if data.variances is not None else None
        trace: dict[str, Any] = {
            'type': 'scatter',
            'mode': 'lines+markers',
            'name': curve.name,
            'showlegend': True,
            'x': _listed(_centres(data.coords[dim], data.size)),
            'y': _listed(data.values),
            'hovertemplate': hover(errors is not None),
            'marker': {'size': 4, 'color': curve.color},
            'line': {
                'width': 1.5,
                'color': curve.color,
                'dash': 'dash' if curve.dashed else 'solid',
            },
            'opacity': 0.55 if curve.dashed else 1.0,
        }
        if errors is not None:
            trace['customdata'] = _listed(errors)
            trace['error_y'] = {
                'type': 'data',
                'array': _listed(errors),
                'thickness': 1,
                'width': 2,
                'color': curve.color,
            }
        traces.append(trace)
    x = np.concatenate([c.data.coords[dim].values for c in curves])
    y = np.concatenate([c.data.values for c in curves])
    return {
        'data': traces,
        'layout': {
            'xaxis': _axis(first.coords[dim], dim, x, xscale),
            'yaxis': _axis(first.data, quantity, y, yscale),
            'meta': {'quantity': quantity},
        },
    }


def heatmap(image: Image, hues: Sequence[str], label: str = '') -> dict[str, Any]:
    """
    A figure of ``image`` as a heatmap, with a cross at each marker, in the
    colours ``hues`` in order.

    The colour bar is titled by the quantity, which is also
    ``layout.meta.quantity``, for the page's title. A ``label`` is
    ``layout.meta.label``, for the title of the figure. Bin edges bound the cells.
    A masked value, NaN or infinity is blank. On the scale ``'log'`` the colours are
    of log10 of the values, a value not above zero is blank, the colour bar
    labels the values, and hover shows the values. If the coordinates share a
    unit, both axes have one scale. Raises ``ValueError`` for an array that is
    not 2-D or lacks a 1-D coordinate of a dimension.
    """
    data = image.data
    if data.ndim != 2 or any(
        d not in data.coords or data.coords[d].dims != (d,) for d in data.dims
    ):
        raise ValueError('only a 2-D image with a 1-D coordinate per dim is drawn')
    ydim, xdim = data.dims
    x, y = data.coords[xdim], data.coords[ydim]
    values = data.values.astype(float)
    for mask in data.masks.values():
        values[mask.broadcast(sizes=data.sizes).values] = np.nan
    at = f'{xdim} = %{{x:.4g}} {_unit(x)}<br>{ydim} = %{{y:.4g}} {_unit(y)}'
    log = image.scale == 'log'
    value = '%{customdata:.4g}' if log else '%{z:.4g}'
    trace: dict[str, Any] = {
        'type': 'heatmap',
        'x': _listed(x.values),
        'y': _listed(y.values),
        'colorscale': 'Viridis',
        'colorbar': {
            'title': _title(image.quantity, data.data) | {'side': 'right'},
            'exponentformat': 'power',
            'outlinewidth': 0,
        },
        'hoverongaps': False,
        'hovertemplate': (
            f'{at}<br>{image.quantity} = {value} {_unit(data.data)}<extra></extra>'
        ),
    }
    if log:
        logs = np.log10(np.where(values > 0, values, np.nan))
        trace['z'] = _grid(logs)
        trace['customdata'] = _grid(values)
        trace['colorbar'] |= _log_ticks(logs)
    else:
        trace['z'] = _grid(values)
    traces = [trace]
    if markers := image.markers:
        traces.append(
            {
                'type': 'scatter',
                'mode': 'markers',
                'x': [m.x.to(unit=x.unit, dtype='float64').value for m in markers],
                'y': [m.y.to(unit=y.unit, dtype='float64').value for m in markers],
                'text': [m.label for m in markers],
                'marker': {
                    'symbol': 'cross',
                    'size': 14,
                    'color': list(hues),
                    # visible on any colour of the heatmap
                    'line': {'color': 'white', 'width': 1.5},
                },
                'hovertemplate': f'%{{text}}<br>{at}<extra></extra>',
            }
        )
    yaxis = _image_axis(y, ydim)
    if x.unit == y.unit:
        yaxis |= {'scaleanchor': 'x', 'scaleratio': 1}
    return {
        'data': traces,
        'layout': {
            'xaxis': _image_axis(x, xdim),
            'yaxis': yaxis,
            'meta': {'quantity': image.quantity} | ({'label': label} if label else {}),
        },
    }


def _image_axis(var: sc.Variable, name: str) -> dict[str, Any]:
    return {
        'title': _title(name, var),
        'showline': True,
        'mirror': True,
        'ticks': 'outside',
        'showgrid': False,
        # one scale for both axes shrinks the plot, not widens the range
        'constrain': 'domain',
    }


def _grid(values: np.ndarray) -> list[list[float | None]]:
    """
    The values of an image for JSON, to the 4 significant digits that hover
    shows, and an integral value as an integer. The images of a detector have
    many pixels, and all 17 digits of each would make the JSON large.
    """
    return [[_rounded(v) for v in row.tolist()] for row in values]


def _rounded(value: float) -> float | None:
    if not math.isfinite(value):
        return None
    rounded = float(f'{value:.4g}')
    return int(rounded) if rounded.is_integer() else rounded


def _log_ticks(logs: np.ndarray) -> dict[str, Any]:
    """
    The ticks of a colour bar of log10 values ``logs``, labelled with the
    values: at each decade, or at 1, 2 and 5 times each decade if fewer than
    two decades are in range.
    """
    finite = logs[np.isfinite(logs)]
    if not finite.size:
        return {}
    low, high = float(finite.min()), float(finite.max())
    decades = range(math.floor(low), math.ceil(high) + 1)
    ticks = [float(k) for k in decades if low <= k <= high]
    if len(ticks) >= 2:
        return {'tickvals': ticks, 'ticktext': [f'10<sup>{t:.0f}</sup>' for t in ticks]}
    steps = (k + math.log10(f) for k in decades for f in (1, 2, 5))
    ticks = [t for t in steps if low <= t <= high]
    return {'tickvals': ticks, 'ticktext': [f'{10**t:.3g}' for t in ticks]}
