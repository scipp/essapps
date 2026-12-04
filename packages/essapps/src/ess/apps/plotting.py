# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Decisions about plots that need no widget library.

Which dimensions of an array get a slider, which values a plot configured for a
spec reads, and the views of a record: a :class:`View` returns scipp data and
its kind, such as :class:`Curve`, and a GUI draws it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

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

    ``function`` accepts the record's outputs, as an instance of ``spec.outputs``,
    and returns a figure. Each param in ``inputs`` refers to a whole output.
    ``function`` receives the value of that output as a keyword argument named as
    the param. For example, a plot draws a mask on the detector image that the
    mask was computed from::

        Plot(masks_on_image, inputs=('detector',))

    """

    function: Callable[..., Any]
    inputs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Curve:
    """
    One 1-D array per record, with the quantity of its values. The curves of
    several records share the axes, so a GUI draws them in one figure.
    """

    data: sc.DataArray
    quantity: str
    overlay: ClassVar[bool] = True


@dataclass(frozen=True)
class Curves:
    """
    Several 1-D arrays of one record by label, such as I(Q) by wavelength band,
    with the quantity of their values. A GUI draws one record per figure.
    """

    curves: Mapping[str, sc.DataArray]
    quantity: str
    overlay: ClassVar[bool] = False


@dataclass(frozen=True, kw_only=True)
class View:
    """
    A view of a record, called ``title``.

    ``function`` accepts the record's outputs, as an instance of
    ``spec.outputs``, and returns an instance of ``returns``. It receives the
    value of each param in ``inputs`` as a keyword argument named as the param
    (:func:`evaluate`). ``returns`` is stated, so that a GUI knows whether
    the views of several records overlay before it reads an output.
    """

    title: str
    function: Callable[..., Curve | Curves]
    returns: type[Curve | Curves]
    inputs: tuple[str, ...] = ()


def outputs_of[M: BaseModel](client: Client, record: Record, model: type[M]) -> M:
    """
    The outputs of ``record`` as an instance of ``model``, the ``outputs`` of its
    spec, not validated. An output that the record lacks is ``None``.
    """
    values = client.output(record)
    return model.model_construct(**{n: values.get(n) for n in model.model_fields})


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
) -> Curve | Curves:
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
        outputs_of(client, record, outputs),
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
