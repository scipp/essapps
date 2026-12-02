# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Which output of which spec may fill which parameter of which spec.

It is derived from the field types alone, by the rule of
:func:`~ess.spec.field_types.fits`, as a request is checked when it is
submitted. A spec is named ``name/vN`` as in a file of digests, so two
versions of one spec are two specs here.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from pydantic import BaseModel

from . import field_types
from ._workflow_spec import WorkflowSpec


class Fit(NamedTuple):
    """
    An output that fits a type: as a whole, or by one element of a list or
    dict output if ``element``, referred to as ``record.ref(output, key)``.
    """

    output: str
    element: bool


def outputs_fitting(spec: WorkflowSpec[Any, Any], tp: Any) -> list[Fit]:
    """
    The outputs of ``spec`` whose data fit ``tp``, as a whole or by element,
    in the order of the outputs model::

        class Outputs(BaseModel):
            centre: Centre
            centres: list[Centre]

        outputs_fitting(spec, Centre)
        # [Fit('centre', element=False), Fit('centres', element=True)]
    """
    found = []
    for name, info in spec.outputs.model_fields.items():
        data, _ = field_types.optional(info.annotation)
        for element, tested in ((False, data), (True, field_types.element(data))):
            if tested is not None and field_types.fits(tested, tp):
                found.append(Fit(name, element))
    return found


class Edge(NamedTuple):
    """
    An output of the spec ``producer`` that may fill the parameter at
    ``param`` of the spec ``consumer``.

    ``param`` is the position of the field in the params model: field names
    joined by dots, ``[]`` for any element of a list, and the tag of an
    alternative of a union of groups, as in pydantic's errors::

        'beam_centre'
        'samples[].transmission'
        'centre.find.mask'          # centre: Annotated[GivenCentre | FindCentre, ...]

    ``element`` is true if one element of the output, a list or a dict, fits.
    As text, such an output is marked ``[]``::

        centre/v1:centre -> sans-iofq/v1:beam_centre
        slices/v1:slices[] -> sans-iofq/v1:samples[].range
    """

    producer: str
    output: str
    consumer: str
    param: str
    element: bool

    def __str__(self) -> str:
        output = f'{self.output}[]' if self.element else self.output
        return f'{self.producer}:{output} -> {self.consumer}:{self.param}'


def edges(specs: Iterable[WorkflowSpec[Any, Any]]) -> list[Edge]:
    """
    The edges between ``specs``, sorted: from each output to each
    ``Referenced[T]`` field that it fits, at any depth.

    Raises
    ------
    ValueError
        If two specs have the same name and version.
    """
    named: dict[str, WorkflowSpec[Any, Any]] = {}
    for spec in specs:
        key = f'{spec.name}/v{spec.version}'
        if key in named:
            raise ValueError(f'{key}: two specs of the same name and version')
        named[key] = spec
    # A set, since an output may fit two members, Referenced[A] | Referenced[B].
    return sorted(
        {
            Edge(producer, output, consumer, param, element)
            for consumer, spec in named.items()
            for param, field in references(spec.params).items()
            for tp in field.referenced
            for producer, other in named.items()
            for output, element in outputs_fitting(other, tp)
        }
    )


def references(params: type[BaseModel]) -> dict[str, field_types.FieldShape]:
    """
    The fields of ``params`` that accept ``Referenced[T]``, at any depth, by
    their position as in :class:`Edge`::

        class Params(BaseModel):
            centre: Centre | Referenced[Centre]
            masks: list[Referenced[Masks]]

        references(Params)
        # {'centre': FieldShape(none=False, inline=Group(Centre),
        #                       referenced=(Centre,), metadata=()),
        #  'masks[]': FieldShape(none=False, inline=None,
        #                        referenced=(Masks,), metadata=())}
    """
    return dict(_referenced(params, ''))


def _referenced(
    model: type[BaseModel], at: str
) -> Iterator[tuple[str, field_types.FieldShape]]:
    for name, info in model.model_fields.items():
        yield from _in_field(
            info.annotation, field_types.field_metadata(info), f'{at}{name}'
        )


def _in_field(
    annotation: Any, metadata: tuple[Any, ...], at: str
) -> Iterator[tuple[str, field_types.FieldShape]]:
    field = field_types.shape(annotation, metadata)
    if field.referenced:
        yield at, field
    match field.inline:
        case field_types.List(element):
            yield from _in_field(element, (), f'{at}[]')
        case field_types.Group(group):
            yield from _referenced(group, f'{at}.')
        case field_types.Choice(_, groups):
            for tag, group in groups.items():
                yield from _referenced(group, f'{at}.{tag}.')
