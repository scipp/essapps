# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The views of results (:class:`~ess.apps.plotting.View`) as a Plotly figure: a
``dict`` that Plotly.js draws as it is. So no Plotly package is needed in Python,
and an :class:`~ess.batch.App` with views needs no web server.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import scipp as sc

from ess.apps.plotting import Curve, Curves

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
    value: Curve | Curves


@dataclass(frozen=True)
class Trace:
    """A 1-D curve to draw, named ``name``, ``dashed`` if it is outdated."""

    name: str
    data: sc.DataArray
    color: str
    dashed: bool = False


def drawn(shown: Sequence[Shown]) -> tuple[dict[str, Any], dict[str, str]]:
    """
    A :func:`figure` of the views ``shown``, and the colour of each curve by its
    name in the legend.

    :class:`~ess.apps.plotting.Curve` of several rows overlay: a curve per row
    in the colour of the row (:func:`colors`), named by the row key in the
    legend. :class:`~ess.apps.plotting.Curves` of one row get the palette in
    order, named by label. Raises ``ValueError`` for anything else, such as
    ``Curves`` of several rows.
    """
    curves = [s.value for s in shown if isinstance(s.value, Curve)]
    if curves and len(curves) == len(shown):
        hues = colors([s.index for s in shown])
        traces = [
            Trace(s.name, curve.data, hue, s.outdated)
            for s, curve, hue in zip(shown, curves, hues, strict=True)
        ]
        legend = {s.key: hue for s, hue in zip(shown, hues, strict=True)}
        return figure(traces, quantity=curves[0].quantity), legend
    if len(shown) == 1 and isinstance(value := shown[0].value, Curves):
        hues = colors(range(len(value.curves)))
        legend = dict(zip(value.curves, hues, strict=True))
        traces = [
            Trace(label, data, legend[label], shown[0].outdated)
            for label, data in value.curves.items()
        ]
        return figure(traces, quantity=value.quantity), legend
    raise ValueError('only a Curve of each row, or Curves of one row, are drawn')


def _unit(var: sc.Variable) -> str:
    return '' if var.unit in (None, sc.units.dimensionless) else str(var.unit)


def _axis(var: sc.Variable, name: str, values: np.ndarray) -> dict[str, Any]:
    unit = _unit(var)
    axis: dict[str, Any] = {
        'title': {'text': f'{name} [{unit}]' if unit else name},
        'type': 'log',
        'exponentformat': 'power',
        'showline': True,
        'mirror': True,
        'ticks': 'outside',
    }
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


def figure(curves: Sequence[Trace], *, quantity: str) -> dict[str, Any]:
    """
    A figure of 1-D ``curves`` on log axes, with error bars from their variances.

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
            'xaxis': _axis(first.coords[dim], dim, x),
            'yaxis': _axis(first.data, quantity, y),
            'meta': {'quantity': quantity},
        },
    }
