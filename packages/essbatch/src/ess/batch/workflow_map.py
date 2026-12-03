# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The map of the workflows of a workspace, :func:`workflow_map`, as pydantic
models. The page receives them as JSON, and ``essbatch map`` writes them.

Each workflow is placed in a column. The page (``web/static/map.js``) draws
the edges between the nodes as they are laid out. An edge whose consumer is
not right of its producer closes a cycle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.spec import WorkflowSpec, edges, field_types
from ess.spec.graph import references

from .source import RowSource, can_fill, can_read

if TYPE_CHECKING:
    from .manager import BatchManager


class Param(BaseModel):
    name: str
    title: str


class Output(BaseModel):
    name: str
    title: str


class BatchChoice(BaseModel):
    label: str
    title: str


class Fill(BaseModel):
    """
    An output that may fill a parameter, at its position
    (:class:`ess.spec.graph.Edge`); with ``element``, one element of it.
    ``optional`` is true if the parameter also accepts a value or ``None``.
    """

    output: str
    param: str
    element: bool
    optional: bool


class Unmet(BaseModel):
    """
    Required parameters of a workflow that no result of a batch can fill yet,
    with the workflows that give them, by spec name in the order of their
    columns, and the batches of these.

    A parameter is required if only a reference to a result fills it and it
    has no default. The page shows one line per case::

        givers == []   # Masks: no workflow here gives it.
        batches == []  # Masks: needs a batch of Masks or Create.
        otherwise      # Masks: no row of Morning is done yet.
    """

    params: list[Param]
    givers: list[str]
    batches: list[BatchChoice]


class WorkflowNode(BaseModel):
    """
    A workflow of the map, by spec name, in its ``column``, counted from 0.

    ``needs`` are the parameters that hold a reference or a file, ``gives``
    the outputs. ``sources`` are the row sources that fit it. ``own`` are the
    outputs that may fill a parameter of the workflow itself.
    """

    name: str
    title: str
    column: int
    needs: list[Param]
    unmet: list[Unmet]
    gives: list[Output]
    sources: list[str]
    batches: list[BatchChoice]
    own: list[Fill]


class WorkflowEdge(BaseModel):
    """
    The outputs of the workflow ``producer`` that may fill parameters of the
    workflow ``consumer``.

    ``filled`` is true if a row source can fill ``consumer`` and can
    read a batch of ``producer``, and so fills these parameters in each row.
    """

    producer: str
    consumer: str
    fills: list[Fill]
    filled: bool


class WorkflowMap(BaseModel):
    """The workflows and how their outputs fill parameters, ``nodes`` by column."""

    nodes: list[WorkflowNode]
    edges: list[WorkflowEdge]


def workflow_map(
    specs: Sequence[WorkflowSpec[Any, Any]],
    sources: Mapping[str, RowSource],
    batches: Iterable[tuple[BatchChoice, WorkflowSpec[Any, Any]]],
    with_results: AbstractSet[str],
) -> WorkflowMap:
    """
    The map of ``specs``, one node per spec, with the row sources that fit
    each and the ``batches`` of each, by spec name.

    An edge joins two specs if an output of one may fill a parameter of the
    other (:func:`ess.spec.edges`). An output that may fill a parameter of its
    own spec is a :attr:`WorkflowNode.own` of its node, not an edge.

    ``with_results`` are the labels of the batches with a row whose result a
    reference may read (:attr:`~ess.batch.state.RowState.result_readable`). A
    required parameter is :attr:`WorkflowNode.unmet` unless a batch of a
    workflow that gives it is among them.

    Raises ``ValueError`` if two specs have the same name.
    """
    by_key = {f'{s.name}/v{s.version}': s for s in specs}
    if len({s.name for s in specs}) < len(specs):
        raise ValueError('two specs of the same name')
    accepted = {spec.name: references(spec.params) for spec in specs}
    fills: dict[tuple[str, str], list[Fill]] = {}
    for e in edges(specs):
        pair = (by_key[e.producer].name, by_key[e.consumer].name)
        optional = not accepted[pair[1]][e.param].reference_only
        fill = Fill(
            output=e.output, param=e.param, element=e.element, optional=optional
        )
        fills.setdefault(pair, []).append(fill)
    named = {s.name: s for s in specs}
    linked = [
        WorkflowEdge(
            producer=producer,
            consumer=consumer,
            fills=given,
            filled=any(
                can_fill(source, named[consumer]) and can_read(source, named[producer])
                for source in sources.values()
            ),
        )
        for (producer, consumer), given in fills.items()
        if producer != consumer
    ]
    column = _columns(list(named), [(e.producer, e.consumer) for e in linked])
    held: dict[str, list[BatchChoice]] = {name: [] for name in named}
    for b, of in batches:
        held.setdefault(of.name, []).append(b)
    given = givers(specs)

    def unmet(spec: WorkflowSpec[Any, Any]) -> list[Unmet]:
        fields = spec.params.model_fields
        groups: dict[tuple[str, ...], Unmet] = {}
        for n in accepted[spec.name]:
            if n not in fields or not fields[n].is_required():
                continue
            if not accepted[spec.name][n].reference_only:
                continue
            by = sorted(given.get((spec.name, n), []), key=column.__getitem__)
            offered = [b for g in by for b in held[g]]
            if any(b.label in with_results for b in offered):
                continue
            group = groups.setdefault(
                tuple(by), Unmet(params=[], givers=by, batches=offered)
            )
            group.params.append(Param(name=n, title=field_types.title(n, fields[n])))
        return list(groups.values())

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
            unmet=unmet(spec),
            gives=[
                Output(name=n, title=field_types.title(n, info))
                for n, info in spec.outputs.model_fields.items()
            ],
            sources=[n for n, source in sources.items() if can_fill(source, spec)],
            batches=held[spec.name],
            own=fills.get((spec.name, spec.name), []),
        )
        for spec in specs
    ]
    return WorkflowMap(nodes=sorted(nodes, key=lambda node: node.column), edges=linked)


def workspace_map(
    manager: BatchManager, sources: Mapping[str, RowSource]
) -> WorkflowMap:
    """
    The map of the specs that ``manager`` binds, a node per name in the
    version that a new batch gets, with ``sources`` and the batches of each
    (:func:`workflow_map`). A batch that cannot be loaded is left out.
    """
    read, _ = manager.read_each(
        lambda batch: (
            batch.spec,
            any(s.result_readable for s in batch.state(compare=False).values()),
        )
    )
    return workflow_map(
        manager.specs(),
        sources,
        _choices(manager, {label: spec for label, (spec, _) in read.items()}),
        {label for label, (_, readable) in read.items() if readable},
    )


def batch_choices(
    manager: BatchManager,
) -> list[tuple[BatchChoice, WorkflowSpec[Any, Any]]]:
    """Each batch of ``manager`` with its spec, except those that cannot load."""
    specs, _ = manager.read_each(lambda batch: batch.spec)
    return _choices(manager, specs)


def _choices(
    manager: BatchManager, specs: Mapping[str, WorkflowSpec[Any, Any]]
) -> list[tuple[BatchChoice, WorkflowSpec[Any, Any]]]:
    headers = manager.headers()
    return [
        (BatchChoice(label=label, title=headers[label].title), spec)
        for label, spec in specs.items()
    ]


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
