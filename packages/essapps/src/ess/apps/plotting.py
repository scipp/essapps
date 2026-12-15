# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Decisions about plots that need no widget library.

Which dimensions of an array get a slider, and the views of a record: a
:class:`View` returns scipp data and its kind, and a GUI draws it. The batch
page draws the kinds with Plotly (``ess.batch.plots``), the app of
``ess.apps.panel`` with plopp (``ess.apps.panel.figures``). An application gives
both the same :data:`Views`.

A kind is an item, a curve, an image or a value, and how many of them a record
has:

- :class:`Curve`: one curve per record. The curves of several records overlay.
- :class:`Curves`: several labelled curves of one record, in one figure.
- :class:`Image`: one image per record, in a figure of its own.
- :class:`Images`: several labelled images of one record, side by side.
- :class:`Values`: labelled values of one record, shown as text
  (:meth:`Values.texts`).
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel

from ess.spec import OutputRef

from .client import Client
from .errors import NotReadable
from .records import Record

if TYPE_CHECKING:
    import scipp as sc

    from .texts import PlainValue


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


@dataclass(frozen=True)
class Values:
    """Labelled values of one record, such as the start time of a run."""

    values: Mapping[str, PlainValue]
    overlay: ClassVar[bool] = False

    def texts(self) -> dict[str, str]:
        """
        The text of each value by its label, with the unit of a ``Variable``
        in the label (:func:`~ess.apps.texts.column`)::

            Values({'Position': sc.scalar(5.0, unit='m')}).texts()
            # {'Position [m]': '5'}
        """
        from .texts import column  # only here, since it needs scipp

        columns = (column(label, [value]) for label, value in self.values.items())
        return {label: text for label, (text,) in columns}


type Kind = Curve | Curves | Image | Images | Values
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


def fields(name: str) -> Callable[[RecordOutputs], Values]:
    """
    A view function that returns the fields of the output ``name``, a group,
    each labelled by its title, else by its name::

        View(title='Run', function=fields('info'), returns=Values)

    A list field is one text, a line per item (:func:`~ess.apps.texts.lines`).
    An output that the record lacks has no values. An output read as stored, a
    ``DataGroup``, as of a record of a spec no longer bound, is labelled by its
    keys.
    """

    def values(outputs: RecordOutputs) -> Values:
        from .texts import lines  # only here, since it needs scipp

        group = getattr(outputs, name)
        if group is None:
            return Values({})
        if isinstance(group, Mapping):
            shown = dict(group)
        else:
            shown = {
                info.title or field: getattr(group, field)
                for field, info in type(group).model_fields.items()
            }
        return Values(
            {
                label: lines(value) if isinstance(value, list | tuple) else value
                for label, value in shown.items()
            }
        )

    return values


def slider_dims(sizes: Mapping[str, int]) -> list[str]:
    """The dimensions of an array that get a slider: all but the last two."""
    return list(sizes)[:-2]
