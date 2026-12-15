# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Decisions about plots that need no widget library.

Which dimensions of an array get a slider, and the views of a record: a
:class:`View` returns scipp data and its kind, and a GUI draws it. The batch
page draws the kinds with Plotly (``ess.batch.plots``), the app of
``ess.apps.panel`` with plopp (``ess.apps.panel.figures``). An application gives
both the same :data:`Views`.

A kind is an item, a curve or an image, and how many of them a record has:

- :class:`Curve`: one curve per record. The curves of several records overlay.
- :class:`Curves`: several labelled curves of one record, in one figure.
- :class:`Image`: one image per record, in a figure of its own.
- :class:`Images`: several labelled images of one record, side by side.
- :class:`Table`: labelled values of one record. The tables of several records
  overlay in one table, a column per record.

The values of a :class:`Table` become text here (:func:`table_texts`), so that
every GUI shows the same text.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal

import numpy as np
import scipp as sc
from pydantic import BaseModel

from ess.spec import OutputRef

from .client import Client
from .errors import NotReadable
from .records import Record

type Scale = Literal['linear', 'log']
"""The scale of an axis, or of the colours of an :class:`Image`."""


@dataclass(frozen=True)
class Curve:
    """
    One 1-D array per record, with the quantity of its values. The curves of
    several records share the axes, so a GUI draws them in one figure.
    ``xscale`` and ``yscale`` are the scales of the axes that a GUI starts with;
    a person may change them.
    """

    data: sc.DataArray
    quantity: str
    xscale: Scale = 'linear'
    yscale: Scale = 'linear'
    overlay: ClassVar[bool] = True


@dataclass(frozen=True)
class Curves:
    """
    Several 1-D arrays of one record by label, such as I(Q) by wavelength band,
    with the quantity of their values. A GUI draws one record per figure.
    ``xscale`` and ``yscale`` are as of :class:`Curve`.
    """

    curves: Mapping[str, sc.DataArray]
    quantity: str
    xscale: Scale = 'linear'
    yscale: Scale = 'linear'
    overlay: ClassVar[bool] = False


@dataclass(frozen=True)
class Marker:
    """
    A point on an :class:`Image`, named ``label`` in a legend. ``x`` and ``y``
    are scalars in the units of the image's coordinates, or convertible to them.
    """

    x: sc.Variable
    y: sc.Variable
    label: str = ''


@dataclass(frozen=True)
class Image:
    """
    A 2-D array of one record, with the quantity of its values and markers on
    it. The dims are ``(y, x)``, as scipp draws them. ``scale`` is the scale of
    the colours: counts on a detector need ``'log'``. A GUI draws one record per
    figure.
    """

    data: sc.DataArray
    quantity: str
    markers: Sequence[Marker] = ()
    scale: Scale = 'linear'
    overlay: ClassVar[bool] = False


@dataclass(frozen=True)
class Images:
    """
    Several :class:`Image` of one record by label, such as the detector image
    of each bank. Each keeps its quantity, markers and colour scale. A GUI
    draws one record, the images side by side, each titled by its label.
    """

    images: Mapping[str, Image]
    overlay: ClassVar[bool] = False


type TableValue = str | int | float | bool | sc.Variable | None
"""A value of a :class:`Table`. A ``Variable`` is a scalar."""


@dataclass(frozen=True)
class Table:
    """
    Labelled values of one record, such as the start time of a run. A GUI shows
    the tables of several records as one, with a row per label and a column per
    record (:func:`table_texts`).
    """

    values: Mapping[str, TableValue]
    overlay: ClassVar[bool] = True


type Kind = Curve | Curves | Image | Images | Table
"""What a :class:`View` returns."""


@dataclass(frozen=True, kw_only=True)
class View:
    """
    A view of a record, called ``title``.

    ``function`` accepts the record's outputs (:class:`RecordOutputs`) and
    returns an instance of ``returns``. It receives the
    value of each param in ``inputs`` as a keyword argument named as the param
    (:func:`evaluate`). ``returns`` is stated, so that a GUI knows whether
    the views of several records overlay before it reads an output.
    """

    title: str
    function: Callable[..., Kind]
    returns: type[Kind]
    inputs: tuple[str, ...] = ()


type Views = Mapping[str, Sequence[View]]
"""
The views of the records of a spec, by spec name: one list for the records of
every version of the spec.
"""


class RecordOutputs:
    """
    The outputs of ``record`` as attributes, named as the fields of ``model``,
    the ``outputs`` of its spec. The values are not validated.

    An output is read at its first access, and once. An output that the record
    lacks, such as one that the workflow did not return, is ``None``. A name
    that is no field of ``model`` raises ``AttributeError``, and an output of a
    record with no output readable, such as a cleared one, raises ``NotReadable``.
    """

    def __init__(self, client: Client, record: Record, model: type[BaseModel]) -> None:
        self._client = client
        self._record = record
        self._names = tuple(model.model_fields)
        self._values: dict[str, Any] = {}

    @functools.cached_property
    def _readable(self) -> tuple[str, ...]:
        return self._client.readable(self._record)

    def __getattr__(self, name: str) -> Any:
        # Called only for an attribute not set. An output's name never starts
        # with "_", and so a copy, which has none set, does not recurse.
        if name.startswith('_'):
            raise AttributeError(name)
        if name not in self._names:
            raise AttributeError(f'{self._record.spec} has no output {name!r}')
        if name not in self._values:
            # With no output readable, such as of a cleared record, the read
            # raises and says why, as the record does not lack every output.
            lacks = bool(self._readable) and name not in self._readable
            value = None if lacks else self._client.output(self._record, name)
            self._values[name] = value
        return self._values[name]


def evaluate(
    view: View, client: Client, record: Record, outputs: type[BaseModel]
) -> Kind:
    """
    ``view`` of ``record``, whose spec's outputs are ``outputs``.

    A param in ``view.inputs`` that holds a reference is passed as the value of
    the output it refers to. Any other param is passed as it is.

    Raises ``TypeError`` if the view returns no instance of ``view.returns``,
    ``ValueError`` if a param in ``view.inputs`` references an element of an
    output, ``NotReadable`` if an output it references is no longer readable,
    and what the view raises.
    """
    params = record.request.params
    inputs = {name: _input(name, params[name], client) for name in view.inputs}
    shown = view.function(RecordOutputs(client, record, outputs), **inputs)
    if not isinstance(shown, view.returns):
        raise TypeError(
            f'the view {view.title} returned a {type(shown).__name__}, '
            f'not a {view.returns.__name__}'
        )
    return shown


def _input(name: str, value: Any, client: Client) -> Any:
    """The value of the param ``name``, or of the output it references."""
    if not isinstance(value, OutputRef):
        return value
    if value.key is not None:
        raise ValueError(f'{name} does not reference a whole output')
    (source,) = client.records(ids=[value.record])
    try:
        return client.output(source, value.output)
    except NotReadable as error:
        raise NotReadable(
            f'{name} is no longer available. Compute it again, and this '
            f'record from the result ({error})'
        ) from error


def fields(name: str) -> Callable[[RecordOutputs], Table]:
    """
    A view function that tables the fields of the output ``name``, a group,
    each labelled by its title, else by its name::

        View(title='Run', function=fields('info'), returns=Table)

    An output that the record lacks is an empty table. An output read as
    stored, a ``DataGroup``, as of a record of a spec no longer bound, is
    labelled by its keys.
    """

    def table(outputs: RecordOutputs) -> Table:
        group = getattr(outputs, name)
        if group is None:
            return Table({})
        if isinstance(group, Mapping):
            return Table(dict(group))
        return Table(
            {
                info.title or field: getattr(group, field)
                for field, info in type(group).model_fields.items()
            }
        )

    return table


def text(value: TableValue, *, unit: bool = True, digits: int | None = 6) -> str:
    """
    ``value`` as text, with the unit of a ``Variable`` unless ``unit`` is false::

        text(sc.scalar(5000.0, unit='mm'))                   # '5000 mm'
        text(sc.datetime('2026-11-30T10:02:11', unit='ns'))  # '2026-11-30T10:02:11'
        text(0.1 + 0.2)                                      # '0.3'
        text(None)                                           # ''

    A float has ``digits`` significant digits, or all with ``digits=None``, as
    a file needs. A ``Variable`` that is not a scalar is
    named by its sizes, ``'array (x: 3)'``, and not shown: a column of the batch
    table shows such a value of a wrong output, and the other cells stay.
    """
    if isinstance(value, sc.Variable):
        if value.ndim:
            sizes = ', '.join(f'{d}: {n}' for d, n in value.sizes.items())
            return f'array ({sizes})'
        if value.dtype == sc.DType.datetime64:
            return _datetime(value.value)
        shown = text(value.value, digits=digits)
        return f'{shown} {_unit(value)}' if unit and _unit(value) else shown
    if value is None:
        return ''
    if isinstance(value, float | np.floating) and digits is not None:
        return f'{value:.{digits}g}'
    return str(value)


def _datetime(value: np.datetime64) -> str:
    """``value`` in ISO 8601, without the zeros that end its fraction of a second."""
    shown = np.datetime_as_string(value)
    return shown.rstrip('0').rstrip('.') if '.' in shown else shown


def _unit(value: TableValue) -> str:
    """
    The unit of a scalar ``Variable`` to show: none for a datetime, an array, or
    dimensionless.
    """
    if (
        not isinstance(value, sc.Variable)
        or value.ndim
        or value.dtype == sc.DType.datetime64
    ):
        return ''
    return '' if value.unit in (None, sc.units.dimensionless) else str(value.unit)


def column(label: str, values: Sequence[TableValue]) -> tuple[str, list[str]]:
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


def table_texts(tables: Sequence[Table]) -> dict[str, list[str]]:
    """
    ``tables`` as one table of text: a list per label, with the unit of its
    values (:func:`column`), and a text per table, empty if the table lacks the
    label. The labels are in order of first appearance.
    """
    labels = dict.fromkeys(label for table in tables for label in table.values)
    return dict(
        column(label, [table.values.get(label) for table in tables]) for label in labels
    )


def slider_dims(sizes: Mapping[str, int]) -> list[str]:
    """The dimensions of an array that get a slider: all but the last two."""
    return list(sizes)[:-2]
