# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Plain values as text, the same in every GUI and in table files: a value of
:class:`~ess.apps.plotting.Values`, and a column of plain outputs.

It needs scipp.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import scipp as sc

type PlainValue = str | int | float | bool | sc.Variable | None
"""A value that shows as text. A ``Variable`` is a scalar."""


def text(value: PlainValue, *, unit: bool = True, digits: int | None = 6) -> str:
    """
    ``value`` as text, with the unit of a ``Variable`` unless ``unit`` is false::

        text(sc.scalar(5000.0, unit='mm'))                   # '5000 mm'
        text(sc.scalar(1.5, variance=0.25, unit='m'))        # '1.5 ± 0.5 m'
        text(sc.datetime('2026-11-30T10:02:11', unit='ns'))  # '2026-11-30 10:02:11 UTC'
        text(0.1 + 0.2)                                      # '0.3'
        text(None)                                           # ''

    A float has ``digits`` significant digits, or all with ``digits=None``, as
    a file needs; so has the standard deviation of a ``Variable`` with
    variances. A datetime of scipp carries no time zone. It is shown as UTC,
    since ESS files state times in UTC.

    Raises ``TypeError`` for any other value, such as a list, a ``DataArray``,
    or a ``Variable`` that is not 0-d.
    """
    if isinstance(value, sc.Variable) and value.ndim == 0:
        if value.dtype == sc.DType.datetime64:
            return _datetime(value.value)
        shown = text(value.value, digits=digits)
        if value.variance is not None:
            shown += f' ± {text(float(np.sqrt(value.variance)), digits=digits)}'
        return f'{shown} {_unit(value)}' if unit and _unit(value) else shown
    if value is None:
        return ''
    if isinstance(value, float | np.floating) and digits is not None:
        return f'{value:.{digits}g}'
    if isinstance(value, str | int | float | np.generic):
        return str(value)
    raise TypeError(
        f'a {type(value).__name__} has no text: a value to show as text is text, '
        'a number, true or false, or a 0-d Variable'
    )


def lines(values: Sequence[PlainValue]) -> str:
    """
    The text of each of ``values`` (:func:`text`), one per line, such as the
    files that an export wrote::

        lines(['a.h5', 'b.h5'])  # 'a.h5\nb.h5'
    """
    return '\n'.join(text(v) for v in values)


def _datetime(value: np.datetime64) -> str:
    """``value`` in UTC, without the zeros that end its fraction of a second."""
    shown = np.datetime_as_string(value).replace('T', ' ')
    if '.' in shown:
        shown = shown.rstrip('0').rstrip('.')
    return f'{shown} UTC'


def _unit(value: PlainValue) -> str:
    """The unit of a ``Variable`` to show: none for a datetime or dimensionless."""
    if not isinstance(value, sc.Variable) or value.dtype == sc.DType.datetime64:
        return ''
    return '' if value.unit in (None, sc.units.dimensionless) else str(value.unit)


def column(label: str, values: Sequence[PlainValue]) -> tuple[str, list[str]]:
    """
    ``label`` with the unit that ``values`` share, and the text of each value
    (:func:`text`) without that unit::

        column('Position', [sc.scalar(5.0, unit='m'), None])
        # ('Position [m]', ['5', ''])

    If the units differ, the label has none and each text has its own, so that
    no value shows in a unit it lacks. ``None`` has no unit.
    """
    units = {_unit(v) for v in values if v is not None}
    if len(units) > 1:
        return label, [text(v) for v in values]
    shared = units.pop() if units else ''
    return f'{label} [{shared}]' if shared else label, [
        text(v, unit=False) for v in values
    ]
