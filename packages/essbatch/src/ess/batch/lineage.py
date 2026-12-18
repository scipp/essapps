# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row lineage: the rows of batches read that a row of a batch links to, and the
values of the columns that a batch shows from them
(:attr:`.source.RowSource.shows`).

Nothing is stored: a link is read from the parameter cells of a row now. A
cell links its row to a row of a batch read in two ways::

    'r4.iofq'      the row whose result it is: the member of record r4,
                   under the label of r4
    'run:60337'    each row of the batch read that has the file in a
                   parameter cell, such as the row of run 60337 in the batch
                   of the runs

So a link follows a cell that a person edits, and the key of a row plays no
part: a row keyed ``60337-60339+60341`` links to the rows of its runs.

:func:`linked_values` reads the links of all rows of a batch in one pass,
only through the parameters that a column shown names, then the column of
each batch read as it is now. A link by a record to a row that was removed
since is left out there, as no cell holds its value.

Guide: ``packages/essbatch/docs/batch.md``, "Showing a column of a batch read".
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import suppress
from typing import Any, NamedTuple

from ess.spec import OutputRef
from ess.spec.refs import iter_refs

from .intake import Intake
from .manager import BatchManager
from .reduction import known
from .source import Linked


class RowLink(NamedTuple):
    """
    Row ``key`` links to row ``from_key`` of the batch ``from_label``: its cell
    at the parameter ``at`` refers to the result of that row, or to a file
    that a parameter cell of that row refers to too.
    """

    key: str
    at: str
    from_label: str
    from_key: str


def row_links(
    manager: BatchManager, label: str, at: Collection[str], reads: Collection[str]
) -> list[RowLink]:
    """
    The links of the rows of the batch ``label``, through its parameters
    ``at``, to the rows of the batches ``reads``, in the order of the rows and
    their cells. A batch of ``reads`` that was removed or cannot be loaded
    holds no file.

    Raises ``KeyError`` if no batch has the label, and ``ValueError`` if the
    batch cannot be loaded (:meth:`~.manager.BatchManager.batch`).
    """
    refs = {
        key: [
            (str(loc[0]), ref)
            for loc, ref in iter_refs({p: v for p, v in row.items() if p in at})
        ]
        for key, row in manager.batch(label).cells().items()
    }
    ids = {r.record for f in refs.values() for _, r in f if isinstance(r, OutputRef)}
    records = {r.id: r for r in known(manager.client, sorted(ids))}
    holders = _holders(manager, reads)
    links: dict[RowLink, None] = {}
    for key, found in refs.items():
        for at_, ref in found:
            if not isinstance(ref, OutputRef):
                for held in holders.get(str(ref), ()):
                    links[RowLink(key, at_, *held)] = None
            elif (r := records.get(ref.record)) and r.label in reads and r.member:
                links[RowLink(key, at_, r.label, r.member)] = None
    return list(links)


def _holders(
    manager: BatchManager, labels: Collection[str]
) -> dict[str, list[tuple[str, str]]]:
    """
    By file, as a cell holds it, the label and key of each row of the batches
    ``labels`` that has the file in a parameter cell.
    """
    held: dict[str, dict[tuple[str, str], None]] = {}
    for label in labels:
        try:
            cells = manager.batch(label).cells()
        except (KeyError, ValueError):
            continue
        for key, row in cells.items():
            for _, ref in iter_refs(row):
                if not isinstance(ref, OutputRef):
                    held.setdefault(str(ref), {})[label, key] = None
    return {file: list(rows) for file, rows in held.items()}


type Homes = Mapping[str, tuple[Linked, str]]
"""
By name of each column that a batch shows, its :class:`~.source.Linked` and
the label of the batch read that holds the column, its home.
"""


class LinkedValues(NamedTuple):
    """
    The values of a column shown, by row: the column ``column`` of the batch
    read ``label``, whose dtype is ``dtype``, ``None`` if its batch table lacks
    the column or it cannot be read. ``rows`` holds, by key of each row of the
    batch that shows it, the key and the cell of each row of ``label`` that
    the row links to, ``None`` for an empty cell. A row that links to none is
    left out.
    """

    label: str
    column: str
    dtype: str | None
    rows: dict[str, list[tuple[str, Any]]]


def homes(intake: Intake, label: str) -> Homes:
    """
    The columns that the batch ``label`` shows, with their homes. Empty if the
    batch was made without a source, or its source is not registered or
    cannot be read.

    Raises ``KeyError`` if no batch has the label.
    """
    try:
        name = intake.row_source(label)
    except ValueError:  # its source.json cannot be read
        return {}
    source = intake.sources.get(name) if name is not None else None
    if source is None:
        return {}
    upstream = intake.upstream(label)
    return {
        shown: (linked, upstream[linked.read])
        for shown, linked in source.shows.items()
        if linked.read in upstream
    }


def linked_values(
    manager: BatchManager, label: str, shown: Homes
) -> dict[str, LinkedValues]:
    """
    The values of the columns ``shown`` (:func:`homes`) of the batch
    ``label``, by name, each by the rows linked to through its parameter
    ``at`` (:func:`row_links`). A home that was removed or cannot be loaded
    has no rows.

    Raises as :func:`row_links`.
    """
    if not shown:
        return {}
    at = {linked.at for linked, _ in shown.values()}
    links = row_links(manager, label, at, {home for _, home in shown.values()})
    cells: dict[tuple[str, str], tuple[str | None, dict[str, Any]]] = {}
    for column, home in {(c.column, home) for c, home in shown.values()}:
        with suppress(KeyError, ValueError):
            table = manager.batch(home).table()
            if column not in table:
                cells[column, home] = (None, dict.fromkeys(table.index))
                continue
            values = table[column]
            cells[column, home] = (
                str(values.dtype),
                dict(values.astype(object).where(values.notna(), None)),
            )
    found = {}
    for name, (c, home) in shown.items():
        dtype, values = cells.get((c.column, home), (None, {}))
        rows: dict[str, list[tuple[str, Any]]] = {}
        for link in links:
            if (link.at, link.from_label) == (c.at, home) and link.from_key in values:
                rows.setdefault(link.key, []).append(
                    (link.from_key, values[link.from_key])
                )
        found[name] = LinkedValues(home, c.column, dtype, rows)
    return found
