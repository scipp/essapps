# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row sources: code of an application that makes rows of a batch table from
the files, and from the results of another batch.

Guide: ``packages/essbatch/docs/batch.md``, "Writing a row source".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import pandas as pd
from pydantic import BaseModel

from ess.apps.client import Client
from ess.apps.files import Selector
from ess.spec import FileRef

from .table import typed


@dataclass(frozen=True)
class FileInfo:
    """A file and its metadata, as a :data:`RowFunction` receives it."""

    ref: FileRef
    metadata: Mapping[str, Any]


def _file_infos(client: Client, selector: Selector | None = None) -> list[FileInfo]:
    """The files ``selector`` matches, raw files if not given, with their metadata."""
    refs = client.files.list(Selector() if selector is None else selector)
    return [
        FileInfo(*pair) for pair in zip(refs, client.files.metadata(refs), strict=True)
    ]


type RowFunction = Callable[[Sequence[FileInfo]], pd.DataFrame]
"""
A function from the files to the rows of a source.

It returns the key of each row as index, as text; a column per source column,
a file as its name (:func:`~.table.cell_of`); and other columns as notes, such
as ``run`` and ``name``.
"""

type ChainRowFunction = Callable[[Sequence[FileInfo], pd.DataFrame], pd.DataFrame]
"""
A function from the files and the result table of another batch to the rows of
a source, returned as by a :data:`RowFunction`.

The result table is the batch table of the batch read, with the columns that
:func:`~.frames.with_results` adds: ``status``, ``record``, ``failure``,
``published`` and ``newer``. A cell that refers to an output of a row read is
``f'{record}.{output}'``.
"""


@dataclass(frozen=True)
class RowSource:
    """
    A :data:`RowFunction` or :data:`ChainRowFunction`, the columns it fills,
    and the files it receives.

    Parameters
    ----------
    rows:
        A :data:`ChainRowFunction` if ``reads`` is given, else a
        :data:`RowFunction`.
    source_columns:
        The columns that ``rows`` fills, each named as a parameter of the
        specs it fits (:func:`~.intake.fits`). Follow adds a row only once it
        has a value in each.
    selector:
        The files that ``rows`` receives. Raw files if ``None``.
    description:
        For a person: what a row is and how ``rows`` pairs the files.
        ``essbatch sources`` shows it.
    reads:
        The name of the spec of the batch whose result table ``rows``
        receives. Which batch of that spec is chosen when a batch is made
        from the source (:meth:`~.intake.Intake.create`).
    """

    rows: RowFunction | ChainRowFunction
    source_columns: tuple[str, ...]
    selector: Selector | None = None
    description: str = ''
    reads: str | None = None


def rows_of(
    client: Client, source: RowSource, read: pd.DataFrame | None = None
) -> pd.DataFrame:
    """
    The rows that ``source`` makes from the files listed now, and from
    ``read``, the result table of the batch it reads, if it reads one.

    It adds an empty column for each source column that the rows lack, so
    that a batch made before any file is listed has its columns.

    Raises ``ValueError`` if the rows cannot be a table (:func:`~.table.typed`),
    and if ``read`` is given for a source that reads no batch or the reverse.
    """
    if (read is None) != (source.reads is None):
        raise ValueError(
            'give the result table of a batch exactly for a source that reads one'
        )
    files = _file_infos(client, source.selector)
    if read is None:
        frame = cast(RowFunction, source.rows)(files)
    else:
        frame = cast(ChainRowFunction, source.rows)(files, read)
    empty = {
        c: pd.Series(pd.NA, index=frame.index, dtype='string')
        for c in source.source_columns
        if c not in frame.columns
    }
    # Every column is a note: a source knows no spec.
    return typed(frame.assign(**empty), BaseModel)


def complete(given: pd.DataFrame, columns: Collection[str]) -> pd.Series:
    """
    Whether each row of ``given`` has a value in each of ``columns``.

    Raises ``ValueError`` if ``given`` lacks one of ``columns``.
    """
    if lacking := [c for c in columns if c not in given.columns]:
        raise ValueError(
            f'it no longer gives the column {", ".join(sorted(lacking))} that '
            'the batch stores as a source column'
        )
    return given[list(columns)].notna().all(axis=1)


@dataclass(frozen=True)
class Range:
    """
    The rows of a new batch, picked from the complete rows of its source.

    Passed as ``choose`` to :meth:`~.intake.Intake.create` and
    :meth:`~.intake.Intake.marked`. Called on the complete rows, it returns
    those from key ``first`` to key ``last``, both included. An end not given
    is open::

        Range(first='60339')(arrived)   # rows 60339 to the end
        Range(later=True)(arrived)      # no rows

    With ``later``, the batch gets only rows added later, by Follow or by a
    person.

    Raises ``ValueError`` for ``later`` with an end, and when called with ends
    that do not fit the rows.
    """

    first: str | None = None
    last: str | None = None
    later: bool = False

    def __post_init__(self) -> None:
        if self.later and (self.first is not None or self.last is not None):
            raise ValueError(
                'a batch of the rows that arrive later has no first or last'
            )

    def __call__(self, arrived: pd.DataFrame) -> pd.DataFrame:
        if self.later:
            return arrived.iloc[:0]
        first, last = self.first, self.last
        for end in (first, last):
            if end is not None and end not in arrived.index:
                raise ValueError(f'{end} is not a complete row')
        start = 0 if first is None else arrived.index.get_loc(first)
        stop = len(arrived) if last is None else arrived.index.get_loc(last) + 1
        if first is not None and last is not None and stop <= start:
            raise ValueError(f'the row {first} comes after the row {last}')
        return arrived.iloc[start:stop]
