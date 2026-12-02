# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Which output of which spec may fill which parameter of which spec.

The graph is derived from the field types alone, by the rule of
:func:`~ess.spec.field_types.fits`, as a request is checked when it is
submitted. A spec is a node, named ``name/vN`` as in a file of digests, so
two versions of one spec are two nodes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from pydantic import BaseModel

from . import field_types
from ._workflow_spec import WorkflowSpec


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

    ``element`` is true if one element of the output, a list or a dict, fits,
    referred to as ``record.ref(output, key)``.
    """

    producer: str
    output: str
    consumer: str
    param: str
    element: bool

    def __str__(self) -> str:
        return f'{self.producer}:{_output(self)} -> {self.consumer}:{self.param}'


class SpecGraph:
    """
    The edges between ``specs``, from each output to each ``Referenced[T]``
    field that it fits, at any depth.

    Raises
    ------
    ValueError
        If two specs have the same name and version.
    """

    def __init__(self, specs: Iterable[WorkflowSpec[Any, Any]]) -> None:
        self.specs: dict[str, WorkflowSpec[Any, Any]] = {}
        for spec in specs:
            key = f'{spec.name}/v{spec.version}'
            if key in self.specs:
                raise ValueError(f'{key}: two specs of the same name and version')
            self.specs[key] = spec
        outputs = [
            (key, name, *_data(info.annotation))
            for key, spec in self.specs.items()
            for name, info in spec.outputs.model_fields.items()
        ]
        # A set, since an output may fit two members, Referenced[A] | Referenced[B].
        self.edges: list[Edge] = sorted(
            {
                Edge(producer, output, consumer, param, element)
                for consumer, spec in self.specs.items()
                for param, tp in _referenced(spec.params, '')
                for producer, output, whole, item in outputs
                for element, data in ((False, whole), (True, item))
                if data is not None and field_types.fits(data, tp)
            }
        )

    def producers(self, spec: str, param: str) -> list[Edge]:
        """The edges into the parameter at ``param`` of ``spec``, ``'name/vN'``."""
        return [e for e in self.edges if (e.consumer, e.param) == (spec, param)]

    def consumers(self, spec: str, output: str) -> list[Edge]:
        """The edges out of the output ``output`` of ``spec``, ``'name/vN'``."""
        return [e for e in self.edges if (e.producer, e.output) == (spec, output)]

    def text(self) -> str:
        """
        One line per edge, sorted; an element of an output marked ``[]``::

            centre/v1:centre -> sans-iofq/v1:beam_centre
            slices/v1:slices[] -> sans-iofq/v1:samples[].range
        """
        return ''.join(f'{edge}\n' for edge in self.edges)

    def mermaid(self) -> str:
        """A Mermaid flowchart: a node per spec, an arrow per edge."""
        ids = {key: f's{i}' for i, key in enumerate(sorted(self.specs))}
        lines = ['flowchart LR']
        lines.extend(
            f'    {ids[key]}["{_quoted(self.specs[key].title)}<br/>{key}"]'
            for key in sorted(self.specs)
        )
        for e in self.edges:
            label = _quoted(f'{_output(e)} -> {e.param}')
            lines.append(f'    {ids[e.producer]} -- "{label}" --> {ids[e.consumer]}')
        return '\n'.join(lines) + '\n'


def _output(edge: Edge) -> str:
    return f'{edge.output}[]' if edge.element else edge.output


def _data(annotation: Any) -> tuple[Any, Any | None]:
    """The type of an output, and of one of its elements if it is a list or dict."""
    data, _ = field_types.optional(annotation)
    return data, field_types.element(data)


def _referenced(model: type[BaseModel], at: str) -> Iterator[tuple[str, Any]]:
    """Each ``T`` of ``Referenced[T]`` in the fields of ``model``, with its position."""
    for name, info in model.model_fields.items():
        yield from _in_field(
            info.annotation, field_types.field_metadata(info), f'{at}{name}'
        )


def _in_field(
    annotation: Any, metadata: tuple[Any, ...], at: str
) -> Iterator[tuple[str, Any]]:
    field = field_types.shape(annotation, metadata)
    for tp in field.referenced:
        yield at, tp
    match field.inline:
        case field_types.List(element):
            yield from _in_field(element, (), f'{at}[]')
        case field_types.Group(group):
            yield from _referenced(group, f'{at}.')
        case field_types.Choice(_, groups):
            for tag, group in groups.items():
                yield from _referenced(group, f'{at}.{tag}.')


def _quoted(text: str) -> str:
    """``text`` in a quoted Mermaid label, with ``"`` escaped."""
    return text.replace('"', '#quot;')
