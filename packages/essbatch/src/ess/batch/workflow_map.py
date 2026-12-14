# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The map of the workflows of a workspace, :func:`workflow_map`, as pydantic
models. ``essbatch map`` writes them; the batch page shows the unmet needs
of each workflow (:attr:`WorkflowNode.unmet`) and places its network in the
columns of :func:`workflow_columns`.

The map holds, per parameter of each workflow, the outputs that may fill it,
and per workflow the batches that the row sources of its batches read. The
first relation follows from the specs; the second from the batches made, so
it is empty until a batch is made from a source that reads one. Each workflow
is placed in a column.

Guide to the columns and the unmet needs: ``ess/batch/web/README.md``, "The
browser".
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import suppress
from typing import TYPE_CHECKING, Any, NamedTuple

from pydantic import BaseModel

from ess.spec import WorkflowSpec, edges, field_types
from ess.spec.graph import Edge, field_references

from .export import is_export_spec
from .source import RowSource, can_fill, can_read, columns_read, outputs_read

if TYPE_CHECKING:
    from .intake import Intake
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


class Giver(BaseModel):
    """
    An output of the workflow ``spec`` that may fill a position; with
    ``element``, one element of it. ``spec`` may be the workflow of the
    position itself.

    ``filled`` is true if a row source that can fill the workflow of the
    position fills the parameter, and reads this output as a whole from a
    batch of ``spec``.
    """

    spec: str
    output: str
    element: bool
    filled: bool


class Position(BaseModel):
    """
    A place in a parameter that accepts a reference to a result, as
    :attr:`ess.spec.graph.Edge.param` names it, such as ``'masks'`` or
    ``'samples[].transmission'``, and its givers, in the order of the
    columns of their workflows.

    ``optional`` is true if a value written in, or none, fills it too.
    """

    position: str
    optional: bool
    givers: list[Giver]


class Need(BaseModel):
    """
    A parameter that holds a reference to a result or a file, with the
    positions in it that accept a reference; none if it holds files only.
    """

    name: str
    title: str
    positions: list[Position]


class Unmet(BaseModel):
    """
    Required parameters of a workflow that no result of a batch can fill yet,
    with the workflows that give them, by spec name in the order of their
    columns, and the batches of these.

    A parameter is required if only a reference to a result fills it and it
    has no default. A position inside a parameter, such as
    ``samples[].transmission``, is never unmet. The page shows one line per
    case::

        givers == []   # Masks: no workflow here gives it.
        batches == []  # Masks: needs a batch of Masks or Create.
        otherwise      # Masks: no row of Morning has a result yet.
    """

    params: list[Param]
    givers: list[str]
    batches: list[BatchChoice]


class BatchRead(BaseModel):
    """
    A batch that ``source``, the row source of a batch of the node, reads.

    ``spec`` is the workflow of the batch read. ``columns`` and ``outputs``
    are what ``source`` reads of it (:attr:`~ess.batch.source.RowSource.reads`);
    both are empty if the source is not registered.
    """

    source: str
    batch: BatchChoice
    spec: str
    columns: list[str]
    outputs: list[str]


class MadeFrom(NamedTuple):
    """The row source of a batch, and the label of each batch it reads, by name."""

    source: str
    upstream: Mapping[str, str]


class WorkflowNode(BaseModel):
    """
    A workflow of the map, by spec name, in its ``column``, counted from 0.

    ``needs`` are the parameters that hold a reference or a file, ``gives``
    the outputs. ``sources`` are the row sources that fit it, ``reads`` the
    batches that the row sources of its batches read, each once.
    """

    name: str
    title: str
    column: int
    needs: list[Need]
    unmet: list[Unmet]
    gives: list[Output]
    sources: list[str]
    batches: list[BatchChoice]
    reads: list[BatchRead]


class WorkflowMap(BaseModel):
    """
    The workflows, by column, with the outputs that may fill their parameters.
    In a column, the workflows whose batches are read come first.
    """

    nodes: list[WorkflowNode]


def workflow_map(
    specs: Sequence[WorkflowSpec[Any, Any]],
    sources: Mapping[str, RowSource],
    batches: Iterable[tuple[BatchChoice, WorkflowSpec[Any, Any]]],
    with_results: AbstractSet[str],
    made_from: Mapping[str, MadeFrom] | None = None,
) -> WorkflowMap:
    """
    The map of ``specs``, one node per spec, with the row sources that fit
    each and the ``batches`` of each, by spec name.

    The givers of a position are the outputs of ``specs`` that may fill it
    (:func:`ess.spec.edges`).

    ``with_results`` are the labels of the batches with a row whose result a
    reference may read (:attr:`~ess.batch.state.RowState.result_readable`). A
    required parameter is :attr:`WorkflowNode.unmet` unless a batch of a
    workflow that gives it is among them.

    ``made_from`` holds, by label, how a batch made from a row source was made.
    A batch read that is not among ``batches`` is left out of
    :attr:`WorkflowNode.reads`.

    Raises ``ValueError`` if two specs have the same name.
    """
    if len({s.name for s in specs}) < len(specs):
        raise ValueError('two specs of the same name')
    batches = list(batches)
    found = edges(specs)
    made_from = made_from or {}
    reads = _reads(sources, batches, made_from)
    column = workflow_columns(
        [s.name for s in specs],
        {b.label: spec.name for b, spec in batches},
        {label: made.upstream for label, made in made_from.items()},
        _links(specs, found),
    )
    needed = _needs(specs, sources, found, column)
    held: dict[str, list[BatchChoice]] = {n: [] for n in needed}
    for b, of in batches:
        held.setdefault(of.name, []).append(b)

    def unmet(spec: WorkflowSpec[Any, Any]) -> list[Unmet]:
        fields = spec.params.model_fields
        groups: dict[tuple[str, ...], Unmet] = {}
        for need in needed[spec.name]:
            own = {p.position: p for p in need.positions}.get(need.name)
            if own is None or own.optional or not fields[need.name].is_required():
                continue
            by = list(dict.fromkeys(g.spec for g in own.givers))
            offered = [b for g in by for b in held[g]]
            if any(b.label in with_results for b in offered):
                continue
            group = groups.setdefault(
                tuple(by), Unmet(params=[], givers=by, batches=offered)
            )
            group.params.append(Param(name=need.name, title=need.title))
        return list(groups.values())

    nodes = [
        WorkflowNode(
            name=spec.name,
            title=spec.title,
            column=column[spec.name],
            needs=needed[spec.name],
            unmet=unmet(spec),
            gives=[
                Output(name=n, title=field_types.title(n, info))
                for n, info in spec.outputs.model_fields.items()
            ],
            sources=[n for n, source in sources.items() if can_fill(source, spec)],
            batches=held[spec.name],
            reads=reads.get(spec.name, []),
        )
        for spec in specs
    ]
    read = {r.spec for node in nodes for r in node.reads}
    return WorkflowMap(
        nodes=sorted(nodes, key=lambda node: (node.column, node.name not in read))
    )


def _reads(
    sources: Mapping[str, RowSource],
    batches: Sequence[tuple[BatchChoice, WorkflowSpec[Any, Any]]],
    made_from: Mapping[str, MadeFrom],
) -> dict[str, list[BatchRead]]:
    """:attr:`WorkflowNode.reads` of each workflow of ``batches``, by spec name."""
    of = {b.label: (b, spec) for b, spec in batches}
    reads: dict[str, list[BatchRead]] = {}
    for label, made in made_from.items():
        if label not in of:
            continue
        models = s.batches_read if (s := sources.get(made.source)) else {}
        for read_as, read_label in made.upstream.items():
            if read_label not in of:
                continue
            batch, spec = of[read_label]
            columns, outputs = [], []
            if (model := models.get(read_as)) is not None:
                columns = list(columns_read(model))
                with suppress(ValueError):
                    outputs = list(outputs_read(model, spec).values())
            read = BatchRead(
                source=made.source,
                batch=batch,
                spec=spec.name,
                columns=columns,
                outputs=outputs,
            )
            node = reads.setdefault(of[label][1].name, [])
            if read not in node:
                node.append(read)
    return reads


def _needs(
    specs: Sequence[WorkflowSpec[Any, Any]],
    sources: Mapping[str, RowSource],
    found: Sequence[Edge],
    column: Mapping[str, int],
) -> dict[str, list[Need]]:
    """
    The needs of each of ``specs``, by name, with the givers of a position
    from ``found`` sorted by the ``column`` of their workflow, ties in the
    order of ``found``.
    """
    by_key = {_key(s): s for s in specs}
    at: dict[tuple[str, str], list[Edge]] = {}
    for e in found:
        at.setdefault((by_key[e.consumer].name, e.param), []).append(e)

    def needs(spec: WorkflowSpec[Any, Any]) -> list[Need]:
        fillers = [s for s in sources.values() if s.batches_read and can_fill(s, spec)]

        def giver(param: str, e: Edge) -> Giver:
            producer = by_key[e.producer]
            filled = not e.element and any(
                param in s.fills.model_fields and e.output in _outputs_read(s, producer)
                for s in fillers
            )
            return Giver(
                spec=producer.name, output=e.output, element=e.element, filled=filled
            )

        return [
            Need(
                name=n,
                title=field_types.title(n, info),
                positions=[
                    Position(
                        position=position,
                        optional=not field.reference_only,
                        givers=sorted(
                            (giver(n, e) for e in at.get((spec.name, position), [])),
                            key=lambda g: column[g.spec],
                        ),
                    )
                    for position, field in field_references(n, info).items()
                ],
            )
            for n, info in spec.params.model_fields.items()
            if field_types.holds_marker(info.rebuild_annotation())
        ]

    return {spec.name: needs(spec) for spec in specs}


def _outputs_read(source: RowSource, spec: WorkflowSpec[Any, Any]) -> set[str]:
    """
    The outputs of ``spec`` that ``source`` reads of a batch, under any name
    of its reads; none where ``spec`` lacks an output that the name reads.
    """
    found: set[str] = set()
    for model in source.batches_read.values():
        with suppress(ValueError):
            found.update(outputs_read(model, spec).values())
    return found


def spec_links(specs: Sequence[WorkflowSpec[Any, Any]]) -> list[tuple[str, str]]:
    """
    The links between ``specs`` (:func:`ess.spec.edges`), as spec names of
    producer and consumer, which :func:`workflow_columns` accepts.
    """
    return _links(specs, edges(specs))


def _links(
    specs: Sequence[WorkflowSpec[Any, Any]], found: Iterable[Edge]
) -> list[tuple[str, str]]:
    """:func:`spec_links` from ``found``, the edges of ``specs``."""
    name = {_key(s): s.name for s in specs}
    return [(name[e.producer], name[e.consumer]) for e in found]


def _key(spec: WorkflowSpec[Any, Any]) -> str:
    """``spec`` as :func:`ess.spec.edges` names it: ``'iofq/v1'``."""
    return f'{spec.name}/v{spec.version}'


def workspace_map(
    intake: Intake,
    read: Mapping[str, tuple[WorkflowSpec[Any, Any], bool]] | None = None,
) -> WorkflowMap:
    """
    The map of the specs that the manager of ``intake`` binds, a node per name
    in the version that a new batch gets, with the row sources of ``intake``
    and the batches of each (:func:`workflow_map`). A batch that cannot be
    loaded is left out; one whose ``source.json`` cannot be read reads none.
    The export specs (:func:`~.export.is_export_spec`) and their batches are
    left out.

    ``read`` holds, by label, the spec of each batch that can be loaded and
    whether a row of it has a result that a reference may read
    (:attr:`~ess.batch.state.RowState.result_readable`). By default it is read
    from the manager.
    """
    manager = intake.manager
    if read is None:
        read, _ = manager.read_each(
            lambda batch: (
                batch.spec,
                any(s.result_readable for s in batch.state(compare=False).values()),
            )
        )
    made_from: dict[str, MadeFrom] = {}
    for label in read:
        with suppress(ValueError):
            if (source := intake.row_source(label)) is not None:
                made_from[label] = MadeFrom(source, intake.upstream(label))
    return workflow_map(
        [s for s in manager.specs() if not is_export_spec(s)],
        intake.sources,
        _choices(manager, {label: spec for label, (spec, _) in read.items()}),
        {label for label, (_, has_results) in read.items() if has_results},
        made_from,
    )


def batch_choices(
    manager: BatchManager, sources: Mapping[str, RowSource]
) -> dict[str, dict[str, list[BatchChoice]]]:
    """
    The batches of ``manager`` that each of ``sources`` can read
    (:func:`readable`), by the name of the source, then by the name of the
    read (:attr:`~.source.RowSource.batches_read`)::

        batch_choices(manager, {'pairs': PAIRS, 'subtracted': SUBTRACTED})
        # {'pairs': {},
        #  'subtracted': {'runs': [BatchChoice(label='runs', title='Runs')],
        #                 'iofq': []}}

    A batch that cannot load is left out.
    """
    read, _ = manager.read_each(
        lambda batch: (batch.spec, tuple(batch.table().columns))
    )
    headers = manager.headers()
    return {
        name: {
            read_as: [
                BatchChoice(label=label, title=headers[label].title) for label in labels
            ]
            for read_as, labels in reads.items()
        }
        for name, reads in readable(sources, read).items()
    }


def readable(
    sources: Mapping[str, RowSource],
    batches: Mapping[str, tuple[WorkflowSpec[Any, Any], Collection[str]]],
) -> dict[str, dict[str, list[str]]]:
    """
    The labels of the ``batches`` that each of ``sources`` can read
    (:func:`~.source.can_read`), by the name of the source, then by the name
    of the read (:attr:`~.source.RowSource.batches_read`). ``batches`` holds
    the spec and the columns of the batch table of each batch, by label.
    """
    return {
        name: {
            read_as: [
                label
                for label, (spec, held) in batches.items()
                if can_read(model, spec, held)
            ]
            for read_as, model in source.batches_read.items()
        }
        for name, source in sources.items()
    }


def _choices(
    manager: BatchManager, specs: Mapping[str, WorkflowSpec[Any, Any]]
) -> list[tuple[BatchChoice, WorkflowSpec[Any, Any]]]:
    headers = manager.headers()
    return [
        (BatchChoice(label=label, title=headers[label].title), spec)
        for label, spec in specs.items()
    ]


def workflow_columns(
    names: Sequence[str],
    spec_of: Mapping[str, str],
    upstream: Mapping[str, Mapping[str, str]],
    spec_links: Iterable[tuple[str, str]],
) -> dict[str, int]:
    """
    The column of each spec of ``names`` on the map of the workflows.

    ``spec_of`` holds the spec name of each batch and ``upstream`` the batches
    that each batch reads, by label. A batch read links the spec of the batch
    read to the spec of the batch that reads it. ``spec_links`` are the
    :func:`spec_links` of the specs. The batch reads come first: where a spec
    link closes a cycle with them, the batches that exist decide the columns.
    """
    # Grouped by the spec of the batch that reads, in the order of its first
    # batch that reads one. The order decides which link closes a cycle.
    reads: dict[str, list[tuple[str, str]]] = {}
    for label in sorted(upstream):
        if (consumer := spec_of.get(label)) is None:
            continue
        for read in upstream[label].values():
            if read in spec_of:
                reads.setdefault(consumer, []).append((spec_of[read], consumer))
    links = [link for group in reads.values() for link in group]
    return _columns(names, [*links, *spec_links])


def _columns(names: Sequence[str], links: Iterable[tuple[str, str]]) -> dict[str, int]:
    """
    The column of each of ``names``, joined by ``links`` from producer to
    consumer: the longest path to it from a name that no link reaches.

    A link from a name to itself, or with a name not among ``names``, is
    left out. So is a link that would close a cycle with the links before
    it. The names of no link get the column after all others.
    """
    known = set(names)
    links = [
        link
        for link in dict.fromkeys(links)
        if link[0] != link[1] and set(link) <= known
    ]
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
