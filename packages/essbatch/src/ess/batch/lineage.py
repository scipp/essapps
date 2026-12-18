# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row lineage: the rows of other batches that a row of a batch was made from.

Nothing is stored: a link is read from the parameter cells of a row now. A
cell links its row to a row of another batch in two ways::

    'r4.iofq'      the row whose result it is: the member of record r4,
                   under the label of r4
    'run:60337'    each row of a batch read (Intake.upstream) that has the
                   file in a parameter cell, such as the row of run 60337
                   in the batch of the runs

So a link follows a cell that a person edits, and the key of a row plays no
part: a row keyed ``60337-60339+60341`` links to the rows of its runs.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import suppress
from typing import NamedTuple

from ess.spec import OutputRef
from ess.spec.refs import iter_refs

from .intake import Intake
from .manager import BatchManager
from .reduction import known


class RowLink(NamedTuple):
    """
    Row ``key`` of the batch ``label`` was made from row ``from_key`` of the
    batch ``from_label``: its cell at the parameter ``at`` refers to the
    result ``record`` of that row or, where ``record`` is ``None``, to a file
    that a parameter cell of that row refers to too.

    ``removed`` is true if the batch ``from_label`` has no row ``from_key``
    now. Only a link by a record can be removed: a file links only to the
    rows that hold it.
    """

    label: str
    key: str
    at: str
    from_label: str
    from_key: str
    record: str | None = None
    removed: bool = False


def row_links(
    intake: Intake, label: str, keys: Sequence[str] | None = None
) -> list[RowLink]:
    """
    The links of the rows ``keys`` of the batch ``label``, or of all its rows,
    to the rows they were made from, in the order of the rows and their cells.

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
    labels = {r.label for r in records.values()} & manager.headers().keys()
    rows = {other: manager.batch(other).table().index for other in labels}
    links: dict[RowLink, None] = {}
    for key, found in refs.items():
        for loc, ref in found:
            at = str(loc[0])
            if not isinstance(ref, OutputRef):
                for held in holders.get(str(ref), ()):
                    links[RowLink(label, key, at, *held)] = None
            elif (r := records.get(ref.record)) and r.label and r.member:
                removed = r.member not in rows.get(r.label, ())
                links[RowLink(label, key, at, r.label, r.member, r.id, removed)] = None
    return list(links)


def made_from(intake: Intake, label: str, key: str) -> list[RowLink]:
    """The links of row ``key`` of the batch ``label`` (:func:`row_links`)."""
    return row_links(intake, label, [key])


def made_into(intake: Intake, label: str, key: str) -> list[RowLink]:
    """
    The links of the rows of every batch to row ``key`` of the batch
    ``label``: the inverse of :func:`made_from`. A batch that cannot be
    loaded, such as one of a spec that the workspace no longer binds, has
    no links.

    Raises ``KeyError`` if no batch has the label or ``key`` is no row of it.
    """
    if key not in intake.manager.batch(label).table().index:
        raise KeyError(key)
    found: list[RowLink] = []
    for other in intake.manager.headers():
        with suppress(ValueError):
            found += [
                link
                for link in row_links(intake, other)
                if (link.from_label, link.from_key) == (label, key)
            ]
    return found


def _holders(
    manager: BatchManager, labels: Iterable[str]
) -> dict[str, list[tuple[str, str]]]:
    """
    By file, as a cell holds it, the label and key of each row of the batches
    ``labels`` that has the file in a parameter cell.
    """
    held: dict[str, dict[tuple[str, str], None]] = {}
    for label in labels:
        for key, row in manager.batch(label).cells().items():
            for _, ref in iter_refs(row):
                if not isinstance(ref, OutputRef):
                    held.setdefault(str(ref), {})[label, key] = None
    return {file: list(rows) for file, rows in held.items()}
