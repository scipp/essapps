# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Decisions about plots that need no widget library.

Which dimensions of an array get a slider, which values a plot configured for a
spec reads, and the views of a record: a :class:`View` returns scipp data and
its kind, and a GUI draws it.

A kind is an item, a curve or an image, and how many of them a record has:

- :class:`Curve`: one curve per record. The curves of several records overlay.
- :class:`Curves`: several labelled curves of one record, in one figure.
- :class:`Image`: one image per record, in a figure of its own.
- :class:`Images`: several labelled images of one record, a figure each.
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


@dataclass(frozen=True)
class Plot:
    """
    A plot configured for the records of a spec.

    ``function`` accepts the record's outputs (:class:`RecordOutputs`) and returns
    a figure. Each param in ``inputs`` refers to a whole output.
    ``function`` receives the value of that output as a keyword argument named as
    the param. For example, a plot draws a mask on the detector image that the
    mask was computed from::

        Plot(masks_on_image, inputs=('detector',))

    """

    function: Callable[..., Any]
    inputs: tuple[str, ...] = ()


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
    draws one record, a figure per image.
    """

    images: Mapping[str, Image]
    overlay: ClassVar[bool] = False


type Kind = Curve | Curves | Image | Images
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


def read_inputs(
    inputs: Sequence[str], client: Client, record: Record
) -> dict[str, Any]:
    """
    The value of the output that each param ``inputs`` of the request of
    ``record`` refers to.

    Raises
    ------
    ValueError
        If a param holds anything except a reference to a whole output.
    NotReadable
        If the output is no longer readable.
    """
    values = {}
    for name in inputs:
        ref = record.request.params[name]
        if not isinstance(ref, OutputRef) or ref.key is not None:
            raise ValueError(f'{name} does not reference a whole output')
        (source,) = client.records(ids=[ref.record])
        try:
            values[name] = client.output(source, ref.output)
        except NotReadable as error:
            raise NotReadable(
                f'{name} is no longer available. Compute it again, and this '
                f'record from the result ({error})'
            ) from error
    return values


def evaluate(
    view: View, client: Client, record: Record, outputs: type[BaseModel]
) -> Kind:
    """
    ``view`` of ``record``, whose spec's outputs are ``outputs``.

    A param in ``view.inputs`` that holds a reference is read with
    :func:`read_inputs`. Any other param is passed as it is.

    Raises ``TypeError`` if the view returns no instance of ``view.returns``, and
    what :func:`read_inputs` or the view raises.
    """
    params = record.request.params
    refs = [n for n in view.inputs if isinstance(params[n], OutputRef)]
    inputs = {n: params[n] for n in view.inputs if n not in refs}
    shown = view.function(
        RecordOutputs(client, record, outputs),
        **inputs,
        **read_inputs(refs, client, record),
    )
    if not isinstance(shown, view.returns):
        raise TypeError(
            f'the view {view.title} returned a {type(shown).__name__}, '
            f'not a {view.returns.__name__}'
        )
    return shown


def slider_dims(sizes: Mapping[str, int]) -> list[str]:
    """The dimensions of an array that get a slider: all but the last two."""
    return list(sizes)[:-2]
