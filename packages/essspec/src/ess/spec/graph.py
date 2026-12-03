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
from pydantic.fields import FieldInfo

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


_IN_QUOTES = str.maketrans({c: f'\\{c}' for c in '\\"'})
_IN_RECORD = str.maketrans({c: f'\\{c}' for c in '\\"{}|<>'})


def _id(key: str) -> str:
    """``key`` as a quoted DOT identifier."""
    return f'"{key.translate(_IN_QUOTES)}"'


def _cell(text: str) -> str:
    """``text`` as the content of a cell of a record label."""
    return text.translate(_IN_RECORD)


def dot(specs: Iterable[WorkflowSpec[Any, Any]]) -> str:
    """
    The edges between ``specs`` as a Graphviz DOT graph, one statement per line.

    A spec is a node: its reference parameters on the left, its title above
    its name in the middle, its outputs on the right. An edge runs from an
    output to a parameter. It is dashed if the parameter also accepts a value
    written in, or none, and labelled ``[]`` if one element of the output
    fits::

        digraph {
          rankdir=LR
          node [shape=record]
          "centre/v1" [label="{Centre\\ncentre|{<o0> centre}}"]
          "iofq/v1" [label="{{<i0> centre}|Iofq\\niofq|{<o0> n}}"]
          "centre/v1":o0:e -> "iofq/v1":i0:w [style=dashed]
        }

    Raises
    ------
    ValueError
        If two specs have the same name and version.
    """
    specs = list(specs)
    found = edges(specs)
    lines = ['digraph {', '  rankdir=LR', '  node [shape=record]']
    positions: dict[str, list[str]] = {}
    outputs: dict[str, list[str]] = {}
    shapes: dict[str, dict[str, field_types.FieldShape]] = {}
    for spec in specs:
        key = f'{spec.name}/v{spec.version}'
        shapes[key] = references(spec.params)
        positions[key] = list(shapes[key])
        outputs[key] = list(spec.outputs.model_fields)
        left = '|'.join(f'<i{n}> {_cell(p)}' for n, p in enumerate(positions[key]))
        right = '|'.join(f'<o{n}> {_cell(o)}' for n, o in enumerate(outputs[key]))
        middle = f'{_cell(spec.title)}\\n{_cell(spec.name)}'
        parts = ([f'{{{left}}}'] if left else []) + [middle, f'{{{right}}}']
        lines.append(f'  {_id(key)} [label="{{{"|".join(parts)}}}"]')
    for e in found:
        attributes = []
        if not shapes[e.consumer][e.param].reference_only:
            attributes.append('style=dashed')
        if e.element:
            attributes.append('label="[]"')
        suffix = f' [{", ".join(attributes)}]' if attributes else ''
        lines.append(
            f'  {_id(e.producer)}:o{outputs[e.producer].index(e.output)}:e -> '
            f'{_id(e.consumer)}:i{positions[e.consumer].index(e.param)}:w{suffix}'
        )
    lines.append('}')
    return '\n'.join(lines)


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
    return {
        at: field
        for name, info in params.model_fields.items()
        for at, field in field_references(name, info).items()
    }


def field_references(name: str, info: FieldInfo) -> dict[str, field_types.FieldShape]:
    """
    The positions in the field ``name`` of a params model that accept
    ``Referenced[T]``, as :func:`references` gives them::

        class Settings(BaseModel):
            centre: Referenced[Centre]

        class Params(BaseModel):
            settings: Settings

        field_references('settings', Params.model_fields['settings'])
        # {'settings.centre': FieldShape(none=False, inline=None,
        #                                referenced=(Centre,), metadata=())}
    """
    return dict(_in_field(info.annotation, field_types.field_metadata(info), name))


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
