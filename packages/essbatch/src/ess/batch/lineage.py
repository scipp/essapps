# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row lineage: the rows of other batches that a row of a batch was made from,
and the columns that a batch shows from them (:attr:`.source.RowSource.shows`).

Nothing is stored: a link is read from the parameter cells of a row now. A
cell links its row to a row of another batch in two ways::

    'r4.iofq'      the row whose result it is: the member of record r4,
                   under the label of r4
    'run:60337'    each row of a batch read (Intake.upstream) that has the
                   file in a parameter cell, such as the row of run 60337
                   in the batch of the runs

So a link follows a cell that a person edits, and the key of a row plays no
part: a row keyed ``60337-60339+60341`` links to the rows of its runs.

A column shown has no cells in the batch table of the batch that shows it:
:func:`shown_columns` reads the links of all rows of the batch in one pass,
then the column of each batch read as it is now. A link by a record to a row
that was removed since is left out there, as no cell holds its value.

Guide: ``packages/essbatch/docs/batch.md``, "Showing a column of a batch read".
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import suppress
from typing import Any, NamedTuple

import pandas as pd

from ess.spec import OutputRef
from ess.spec.refs import iter_refs

from .intake import Intake
from .manager import BatchManager
from .reduction import known
from .source import Linked


class RowLink(NamedTuple):
    """
    Row ``key`` of the batch ``label`` was made from row ``from_key`` of the
    batch ``from_label``: its cell at the parameter ``at`` refers to the
    result of that row, or to a file that a parameter cell of that row refers
    to too.
    """

    label: str
    key: str
    at: str
    from_label: str
    from_key: str


def row_links(
    intake: Intake, label: str, keys: Sequence[str] | None = None
) -> list[RowLink]:
    """
    The links of the rows ``keys`` of the batch ``label``, or of all its rows,
    to the rows they were made from, in the order of the rows and their cells.
    A batch read that was removed or cannot be loaded holds no file.

    Raises ``KeyError`` if no batch has the label or a key is no row of it,
    and ``ValueError`` if the batch cannot be loaded
    (:meth:`~.manager.BatchManager.batch`).
    """
    manager = intake.manager
    cells = manager.batch(label).cells(keys)
    refs = {key: list(iter_refs(row)) for key, row in cells.items()}
    ids = {r.record for f in refs.values() for _, r in f if isinstance(r, OutputRef)}
    records = {r.id: r for r in known(manager.client, sorted(ids))}
    holders = _holders(manager, intake.upstream(label).values())
    links: dict[RowLink, None] = {}
    for key, found in refs.items():
        for loc, ref in found:
            at = str(loc[0])
            if not isinstance(ref, OutputRef):
                for held in holders.get(str(ref), ()):
                    links[RowLink(label, key, at, *held)] = None
            elif (r := records.get(ref.record)) and r.label and r.member:
                links[RowLink(label, key, at, r.label, r.member)] = None
    return list(links)


def _holders(
    manager: BatchManager, labels: Iterable[str]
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


class ShownColumn(NamedTuple):
    """
    A column that a batch shows: the column ``column`` of the batch read
    ``label``. ``rows`` holds, by key of each row of the batch that shows it,
    the key and the cell of each row of ``label`` that the row links to,
    ``None`` for an empty cell. A row that links to none is left out.
    """

    label: str
    column: str
    rows: dict[str, list[tuple[str, Any]]]


def linked_columns(intake: Intake, label: str) -> dict[str, tuple[Linked, str]]:
    """
    By name of each column that the batch ``label`` shows
    (:attr:`~.source.RowSource.shows`), its :class:`~.source.Linked` and the
    label of the batch read that holds the column. Empty if the batch was made
    without a source, or its source is not registered or cannot be read.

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


def shown_columns(intake: Intake, label: str) -> dict[str, ShownColumn]:
    """
    The columns that the batch ``label`` shows, by name
    (:func:`linked_columns`), each with the rows linked to through its
    parameter ``at`` (:func:`row_links`). A batch read that was removed or
    cannot be loaded has no rows; one whose batch table lacks the column has
    empty cells.

    Raises as :func:`row_links`.
    """
    linked = linked_columns(intake, label)
    if not linked:
        return {}
    manager = intake.manager
    links = row_links(intake, label)
    cells: dict[tuple[str, str], pd.Series] = {}
    for column, home in {(c.column, home) for c, home in linked.values()}:
        with suppress(KeyError, ValueError):
            table = manager.batch(home).table()
            values = table.get(column, pd.Series(None, index=table.index))
            cells[column, home] = values.astype(object).where(values.notna(), None)
    shown = {}
    for name, (c, home) in linked.items():
        values = cells.get((c.column, home), pd.Series())
        rows: dict[str, list[tuple[str, Any]]] = {}
        for link in links:
            if (link.at, link.from_label) == (c.at, home) and link.from_key in values:
                rows.setdefault(link.key, []).append(
                    (link.from_key, values[link.from_key])
                )
        shown[name] = ShownColumn(home, c.column, rows)
    return shown
