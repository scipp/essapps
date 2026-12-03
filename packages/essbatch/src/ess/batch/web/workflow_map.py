# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The map of the workflows of a workspace: :func:`workflow_map`.

The server places each workflow in a column, and the page
(``static/map.js``) draws the edges between the nodes as they are laid out.
An edge whose consumer is not right of its producer closes a cycle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ess.spec import WorkflowSpec, edges, field_types
from ess.spec.graph import references

from ..source import RowSource, can_read, fits
from .models import (
    BatchChoice,
    Fill,
    Need,
    Output,
    Param,
    WorkflowEdge,
    WorkflowMap,
    WorkflowNode,
)


def workflow_map(
    specs: Sequence[WorkflowSpec[Any, Any]],
    sources: Mapping[str, RowSource],
    batches: Iterable[tuple[BatchChoice, WorkflowSpec[Any, Any]]],
) -> WorkflowMap:
    """
    The map of ``specs``, one node per spec, with the row sources that fit
    each and the ``batches`` of each, by spec name.

    An edge joins two specs if an output of one may fill a parameter of the
    other (:func:`ess.spec.edges`). An output that may fill a parameter of its
    own spec is a :attr:`~.models.WorkflowNode.own` of its node, not an edge.

    Raises ``ValueError`` if two specs have the same name.
    """
    by_key = {f'{s.name}/v{s.version}': s for s in specs}
    if len({s.name for s in specs}) < len(specs):
        raise ValueError('two specs of the same name')
    fills: dict[tuple[str, str], list[Fill]] = {}
    for e in edges(specs):
        pair = (by_key[e.producer].name, by_key[e.consumer].name)
        fill = Fill(output=e.output, param=e.param, element=e.element)
        fills.setdefault(pair, []).append(fill)
    accepted = {spec.name: references(spec.params) for spec in specs}

    def optional(consumer: str, param: str) -> bool:
        field = accepted[consumer][param]
        return field.none or field.inline is not None

    named = {s.name: s for s in specs}
    linked = [
        WorkflowEdge(
            producer=producer,
            consumer=consumer,
            fills=given,
            optional=all(optional(consumer, f.param) for f in given),
            filled=any(
                fits(source, named[consumer]) and can_read(source, named[producer])
                for source in sources.values()
            ),
        )
        for (producer, consumer), given in fills.items()
        if producer != consumer
    ]
    column = _columns(list(named), [(e.producer, e.consumer) for e in linked])
    listed = list(batches)
    given = givers(specs)

    def required(spec: WorkflowSpec[Any, Any]) -> list[Need]:
        fields = spec.params.model_fields
        return [
            Need(
                name=n,
                title=field_types.title(n, fields[n]),
                givers=given.get((spec.name, n), []),
            )
            for n, field in accepted[spec.name].items()
            if n in fields and fields[n].is_required() and not optional(spec.name, n)
        ]

    nodes = [
        WorkflowNode(
            name=spec.name,
            title=spec.title,
            column=column[spec.name],
            needs=[
                Param(name=n, title=field_types.title(n, info))
                for n, info in spec.params.model_fields.items()
                if field_types.holds_marker(info.rebuild_annotation())
            ],
            required=required(spec),
            gives=[
                Output(name=n, title=field_types.title(n, info))
                for n, info in spec.outputs.model_fields.items()
            ],
            sources=[n for n, source in sources.items() if fits(source, spec)],
            batches=[b for b, of in listed if of.name == spec.name],
            own=fills.get((spec.name, spec.name), []),
        )
        for spec in specs
    ]
    return WorkflowMap(nodes=sorted(nodes, key=lambda node: node.column), edges=linked)


def givers(specs: Sequence[WorkflowSpec[Any, Any]]) -> dict[tuple[str, str], list[str]]:
    """
    The names of ``specs`` whose outputs may fill each parameter, by the name
    of its spec and its position (:attr:`ess.spec.graph.Edge.param`)::

        givers(specs)[('iofq', 'masks')]
        # ['masks', 'create']
    """
    by_key = {f'{s.name}/v{s.version}': s.name for s in specs}
    found: dict[tuple[str, str], list[str]] = {}
    for e in edges(specs):
        names = found.setdefault((by_key[e.consumer], e.param), [])
        if by_key[e.producer] not in names:
            names.append(by_key[e.producer])
    return found


def _columns(names: Sequence[str], links: Sequence[tuple[str, str]]) -> dict[str, int]:
    """
    The column of each of ``names``, joined by ``links`` from producer to
    consumer: the longest path to it from a name that no link reaches.

    A link that would close a cycle with the links before it is left out of
    the paths. The names of no link get the column after all others.
    """
    after: dict[str, list[str]] = {n: [] for n in names}

    def reaches(start: str, goal: str) -> bool:
        seen, todo = set(), [start]
        while todo:
            if (name := todo.pop()) == goal:
                return True
            if name not in seen:
                seen.add(name)
                todo.extend(after[name])
        return False

    for producer, consumer in links:
        if not reaches(consumer, producer):
            after[producer].append(consumer)
    column = dict.fromkeys(names, 0)
    for _ in names:  # a path has at most len(names) - 1 links
        for producer, consumers in after.items():
            for consumer in consumers:
                column[consumer] = max(column[consumer], column[producer] + 1)
    linked = {name for link in links for name in link}
    last = max((column[n] + 1 for n in linked), default=0)
    return {n: column[n] if n in linked else last for n in names}
