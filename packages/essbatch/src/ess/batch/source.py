# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row sources: code of an application that makes rows of a batch table from
the files, and from the results of another batch.

A source links to specs by the field types of its models alone: its source
columns to the parameters of a spec (:func:`fits`), and what it reads to the
outputs of the spec of the batch read (:func:`outputs_read`).

Guide: ``packages/essbatch/docs/batch.md``, "Writing a row source".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from ess.apps.client import Client
from ess.apps.files import Selector, offered
from ess.spec import FileRef, OutputRef, WorkflowSpec, field_types
from ess.spec.field_types import FieldShape, FileKind, List

from .table import KEY, typed

if TYPE_CHECKING:
    from .reduction import Batch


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

It returns the key of each row as index, as text, and a column per field of
:attr:`RowSource.row`, a file as its name (:func:`~.table.cell_of`). A field
without a column is an empty column.
"""

type ChainRowFunction = Callable[[Sequence[FileInfo], pd.DataFrame], pd.DataFrame]
"""
A function from the files and the outputs read of another batch to the rows of
a source, returned as by a :data:`RowFunction`.

The outputs read have a row per row of the batch read whose status is
``done``, indexed by key, and a column per field of :attr:`RowSource.reads`:
the cell that refers to the output that fits the field, such as ``'r4.iofq'``.
"""


@dataclass(frozen=True)
class RowSource:
    """
    A :data:`RowFunction` or :data:`ChainRowFunction`, the model of its rows,
    and the files it receives.

    Parameters
    ----------
    rows:
        A :data:`ChainRowFunction` if ``reads`` is given, else a
        :data:`RowFunction`.
    row:
        The columns of a row and their types. A field typed
        ``Referenced[T]``, a file field, or a list of either, is a source
        column (:attr:`source_columns`); any other field is a note. A source
        column typed ``| None`` may be empty: Follow adds a row only once it
        has a value in each source column.
    selector:
        The files that ``rows`` receives. Raw files if ``None``.
    description:
        For a person: what a row is and how ``rows`` pairs the files.
        ``essbatch sources`` shows it.
    reads:
        What ``rows`` receives of each row of the batch read, each field
        typed ``Referenced[T]``. Which batch is read is chosen when a batch is
        made from the source (:meth:`~.intake.Intake.create`).

    Raises
    ------
    ValueError
        If a field of ``row`` that holds a reference or a file field, or a
        field of ``reads``, is typed otherwise.
    """

    rows: RowFunction | ChainRowFunction
    row: type[BaseModel]
    selector: Selector | None = None
    description: str = ''
    reads: type[BaseModel] | None = None

    def __post_init__(self) -> None:
        fields = self.row.model_fields
        for name in self.source_columns:
            cell = _cell(_shape(fields[name]))
            if cell.inline is not None and not isinstance(cell.inline, FileKind):
                raise ValueError(
                    f'{self.row.__name__}.{name}: a source column is typed '
                    'Referenced[T], a file field, or a list of either'
                )
        if self.reads is not None:
            for name, info in self.reads.model_fields.items():
                field = _shape(info)
                if field.inline is not None or field.none:
                    raise ValueError(
                        f'{self.reads.__name__}.{name}: a field of reads is '
                        'typed Referenced[T]'
                    )

    @property
    def source_columns(self) -> tuple[str, ...]:
        """The fields of :attr:`row` that hold a reference or a file field."""
        return tuple(
            name
            for name, info in self.row.model_fields.items()
            if field_types.holds_marker(field_types.field_type(info))
        )


def _shape(info: FieldInfo) -> FieldShape:
    return field_types.shape(info.annotation, field_types.field_metadata(info))


def _cell(field: FieldShape) -> FieldShape:
    """``field``, or the shape of its element if it is a list."""
    if isinstance(field.inline, List):
        return field_types.shape(field.inline.element)
    return field


def _fills(column: FieldInfo, parameter: FieldInfo) -> bool:
    """
    Whether a cell of the source column ``column`` fills ``parameter``: each
    reference fits a reference that the parameter accepts, and a file is one
    that a form offers for the parameter (:func:`~ess.apps.files.offered`).
    """
    given, field = _shape(column), _shape(parameter)
    if isinstance(given.inline, List) != isinstance(field.inline, List):
        return False
    given, field = _cell(given), _cell(field)
    if isinstance(given.inline, FileKind) and not (
        isinstance(field.inline, FileKind)
        and offered(field.inline.marker, given.inline.marker.metadata)
    ):
        return False
    return all(
        any(field_types.fits(tp, accepted) for accepted in field.referenced)
        for tp in given.referenced
    )


def unfilled(spec: WorkflowSpec[Any, Any], source: RowSource) -> list[str]:
    """
    The source columns of ``source`` that no parameter of ``spec`` takes: a
    parameter of the same name that a cell of the column fills.
    """
    params, row = spec.params.model_fields, source.row.model_fields
    return [
        name
        for name in source.source_columns
        if name not in params or not _fills(row[name], params[name])
    ]


def fits(spec: WorkflowSpec[Any, Any], source: RowSource | None) -> bool:
    """
    Whether a batch of ``spec`` can be made with ``source``: whether a
    parameter of ``spec`` takes each source column (:func:`unfilled`). With no
    source, every spec fits.
    """
    return source is None or not unfilled(spec, source)


def _fitting(
    reads: type[BaseModel], spec: WorkflowSpec[Any, Any]
) -> dict[str, list[str]]:
    """By field of ``reads``, the outputs of ``spec`` whose type fits it."""
    outputs = spec.outputs.model_fields
    return {
        name: [
            output
            for output, info in outputs.items()
            if any(
                field_types.fits(info.annotation, tp) for tp in _shape(field).referenced
            )
        ]
        for name, field in reads.model_fields.items()
    }


def can_read(source: RowSource, spec: WorkflowSpec[Any, Any]) -> bool:
    """
    Whether ``source`` reads, and can read a batch of ``spec``: whether
    exactly one output of ``spec`` fits each field of its ``reads``.
    """
    return source.reads is not None and all(
        len(found) == 1 for found in _fitting(source.reads, spec).values()
    )


def outputs_read(source: RowSource, spec: WorkflowSpec[Any, Any]) -> dict[str, str]:
    """
    By field of ``source.reads``, the output of ``spec`` that fits it.

    Raises ``ValueError`` if no output or several fit a field.
    """
    fitting = _fitting(cast(type[BaseModel], source.reads), spec)
    problems = []
    for name, found in fitting.items():
        if not found:
            problems.append(f'no output of the spec {spec.name} fits {name}')
        elif len(found) > 1:
            problems.append(
                f'the outputs {", ".join(found)} of the spec {spec.name} each fit '
                f'{name}: the application gives one of them a type of its own'
            )
    if problems:
        raise ValueError('; '.join(problems))
    return {name: found for name, (found,) in fitting.items()}


def _read(source: RowSource, batch: Batch) -> pd.DataFrame:
    """What a :data:`ChainRowFunction` of ``source`` receives of ``batch``."""
    outputs = outputs_read(source, batch.spec)
    states, _ = batch.shown()
    done = {
        key: state.record.id
        for key, state in states.items()
        if state.status == 'done' and state.record is not None
    }
    index = pd.Index(list(done), name=KEY, dtype='string')
    cells = {
        name: pd.array(
            [str(OutputRef(record=r, output=output)) for r in done.values()],
            dtype='string',
        )
        for name, output in outputs.items()
    }
    return pd.DataFrame(cells, index=index)


def rows_of(
    client: Client, source: RowSource, read: Batch | None = None
) -> pd.DataFrame:
    """
    The rows that ``source`` makes from the files listed now, and from the
    batch ``read`` if it reads one, with the dtypes of :attr:`RowSource.row`
    (:func:`~.table.typed`).

    Raises ``ValueError`` if the rows cannot be a table, have a column that
    is no field of the row, or ``source`` cannot read ``read``
    (:func:`outputs_read`); and if ``read`` is given for a source that reads no
    batch or the reverse.
    """
    if (read is None) != (source.reads is None):
        raise ValueError('give the batch read exactly for a source that reads one')
    files = _file_infos(client, source.selector)
    if read is None:
        frame = cast(RowFunction, source.rows)(files)
    else:
        frame = cast(ChainRowFunction, source.rows)(files, _read(source, read))
    fields = source.row.model_fields
    if extra := [c for c in frame.columns if c not in fields]:
        raise ValueError(
            f'the columns {", ".join(map(str, extra))} are no fields of '
            f'{source.row.__name__}: add them to it, or leave them out'
        )
    empty = {
        name: pd.Series(None, index=frame.index, dtype=object)
        for name in fields
        if name not in frame.columns
    }
    return typed(frame.assign(**empty), source.row)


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
