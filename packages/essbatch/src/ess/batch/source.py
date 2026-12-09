# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row sources: code of an application that makes rows of a batch table from
the files table, and from the results of another batch.

A source links to specs in two relations: each field of its ``fills`` to the
parameter of a spec with the same name, if its cells fill that parameter
(:func:`unfit`), and each field of its ``reads`` to the one output of the spec
of the batch read whose type fits it (:func:`outputs_read`).
:func:`rows_of` makes the rows, from the files table (:func:`files_table`)
and from what the row function receives of the batch read (:func:`read_of`).

Guide: ``packages/essbatch/docs/batch.md``, "Writing a row source".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from functools import cached_property
from typing import Any

import pandas as pd
from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo

from ess.apps.client import Client
from ess.apps.files import Selector, offered
from ess.spec import FileRef, OutputRef, WorkflowSpec, field_types, outputs_fitting
from ess.spec.field_types import FieldShape, FileKind, List

from .table import KEY, dtypes, typed

FILE = 'file'
"""The name of the index of the files table: the file of each row."""


def files_table(
    files: Mapping[FileRef, Mapping[str, Any]], metadata: Sequence[str]
) -> pd.DataFrame:
    """
    The files table that a :data:`RowFunction` receives: a row per file of
    ``files``, with the file as index, as a cell holds it, and a column per
    field of ``metadata``, ``None`` where a file lacks the field::

        files_table({FileRef(file='run:1'): {'run': 1, 'role': 'sample'}},
                    ['run', 'can'])
        #        run   can
        # file
        # run:1    1  None
    """
    index = pd.Index([str(ref) for ref in files], name=FILE, dtype='string')
    columns = {
        field: pd.Series([m.get(field) for m in files.values()], index, dtype=object)
        for field in metadata
    }
    return pd.DataFrame(columns, index=index)


type RowFunction = (
    Callable[[pd.DataFrame], pd.DataFrame]
    | Callable[[pd.DataFrame, pd.DataFrame], pd.DataFrame]
)
"""
A function from the tables that a source reads to its rows.

It receives the files table (:func:`files_table`) and, if the source has
:attr:`RowSource.reads`, the outputs read of another batch (:func:`read_of`).
It returns the key of each row as index, as text, and a column per field of
:attr:`RowSource.fills` and :attr:`RowSource.notes`. A field without a column
is an empty column.
"""


class NoNotes(BaseModel):
    """The notes of a source without notes."""


@dataclass(frozen=True)
class RowSource:
    """
    A :data:`RowFunction`, the models of its rows, and what it receives.

    Parameters
    ----------
    rows:
        Has a second parameter if ``reads`` is given.
    fills:
        The source columns: the parameters that a row fills, of the specs
        that the source can fill (:func:`unfit`). A row is complete once it has
        a value in each.
    notes:
        The other columns of a row, such as a name; never part of a request.
    metadata:
        The fields of the metadata of a file that ``rows`` receives, each as a
        column of the files table.
    reads:
        What ``rows`` receives of each row of the batch read, each field
        typed ``Referenced[T]``. Which batch is read is chosen when a batch is
        made from the source (:meth:`~.intake.Intake.create`).
    selector:
        The files that are the rows of the files table. Raw files if ``None``.
    description:
        For a person: what a row is and how ``rows`` pairs the files.
        ``essbatch sources`` shows it.

    Raises
    ------
    ValueError
        If a field of ``fills`` is typed ``| None``, a field is in ``fills``
        and in ``notes``, a column cannot be typed (:func:`~.table.dtypes`),
        or ``reads`` has no field or a field not typed ``Referenced[T]``.
    """

    rows: RowFunction
    _: KW_ONLY
    fills: type[BaseModel]
    notes: type[BaseModel] = NoNotes
    metadata: tuple[str, ...] = ()
    reads: type[BaseModel] | None = None
    selector: Selector | None = None
    description: str = ''

    def __post_init__(self) -> None:
        fills, notes = self.fills, self.notes
        for name, info in fills.model_fields.items():
            if _shape(info).none:
                raise ValueError(
                    f'{fills.__name__}.{name}: a cell may be empty until its value '
                    'exists, so | None has nothing to say: remove it'
                )
        if both := sorted(fills.model_fields.keys() & notes.model_fields.keys()):
            raise ValueError(
                f'{", ".join(both)}: a field of {fills.__name__} and of '
                f'{notes.__name__}; a column is a source column or a note'
            )
        for model in (fills, notes):
            try:
                dtypes(model)
            except ValueError as error:  # noqa: PERF203
                raise ValueError(f'{model.__name__}: {error}') from None
        if self.reads is not None:
            reads = self.reads
            if not reads.model_fields:
                raise ValueError(f'{reads.__name__} has no field, so it reads nothing')
            for name, info in reads.model_fields.items():
                field = _shape(info)
                if field.inline is not None or field.none or len(field.referenced) != 1:
                    raise ValueError(
                        f'{reads.__name__}.{name}: a field of reads is typed '
                        'Referenced[T]'
                    )

    @property
    def source_columns(self) -> tuple[str, ...]:
        """The fields of :attr:`fills`."""
        return tuple(self.fills.model_fields)

    @cached_property
    def _row(self) -> type[BaseModel]:
        """The columns of a row with their types: ``fills`` and ``notes``."""
        return create_model('Row', __base__=(self.fills, self.notes))


def _shape(info: FieldInfo) -> FieldShape:
    return field_types.shape(info.annotation, field_types.field_metadata(info))


def _cell(field: FieldShape) -> FieldShape:
    """``field``, or the shape of its element if it is a list."""
    if isinstance(field.inline, List):
        return field_types.shape(field.inline.element)
    return field


def _fills(given: FieldInfo, parameter: FieldInfo) -> bool:
    """
    Whether a cell of a source column of type ``given`` fills ``parameter``.

    A reference fits a reference that the parameter accepts
    (:func:`~ess.spec.field_types.fits`). A file is one that a form offers
    for the parameter (:func:`~ess.apps.files.offered`). A value of any other
    type fills a parameter of the same type, ``| None`` on the parameter
    aside.
    """
    have, want = _shape(given), _shape(parameter)
    if isinstance(have.inline, List) != isinstance(want.inline, List):
        return False
    cell, accepted = _cell(have), _cell(want)
    if cell.inline is None:
        return all(
            any(field_types.fits(tp, a) for a in accepted.referenced)
            for tp in cell.referenced
        )
    if isinstance(cell.inline, FileKind) and not cell.referenced:
        return isinstance(accepted.inline, FileKind) and offered(
            accepted.inline.marker, cell.inline.marker.metadata
        )
    return (have.inline, have.referenced) == (want.inline, want.referenced)


def _described(info: FieldInfo) -> str:
    """The type of a field in words: ``Referenced[IofQ]``, ``File(kind='raw')``."""
    field = _shape(info)
    cell = _cell(field)
    if isinstance(cell.inline, FileKind) and not cell.referenced:
        text = repr(cell.inline.marker)
    elif cell.inline is None:
        text = ' | '.join(
            f'Referenced[{field_types.type_name(t)}]' for t in cell.referenced
        )
    else:
        return field_types.type_name(info.annotation)
    return f'list[{text}]' if isinstance(field.inline, List) else text


def unfit(source: RowSource, spec: WorkflowSpec[Any, Any]) -> list[str]:
    """
    Why ``source`` cannot fill a batch of ``spec``, a reason per column;
    empty if it can.

    A source can fill a spec if each field of :attr:`RowSource.fills` is a
    parameter of the same name that its cells fill, and no field of
    :attr:`RowSource.notes` has the name of a parameter.
    """
    params = spec.params.model_fields
    why: list[str] = []
    for name, info in source.fills.model_fields.items():
        if name not in params:
            why.append(f'{name}: {spec.name} has no parameter of that name')
        elif not _fills(info, params[name]):
            why.append(
                f'{name}: the parameter of {spec.name} accepts '
                f'{_described(params[name])}, not {_described(info)}'
            )
    why += [
        f'{name}: a note with the name of a parameter of {spec.name}; rename the note'
        for name in source.notes.model_fields
        if name in params
    ]
    return why


def can_fill(source: RowSource, spec: WorkflowSpec[Any, Any]) -> bool:
    """Whether ``source`` can fill a batch of ``spec`` (:func:`unfit`)."""
    return not unfit(source, spec)


def outputs_read(source: RowSource, spec: WorkflowSpec[Any, Any]) -> dict[str, str]:
    """
    By field of :attr:`RowSource.reads`, the output of ``spec`` that fills it:
    the one whole output whose type fits the field.

    Raises ``ValueError`` if ``source`` reads no batch, or if no output or
    several fit a field.
    """
    if source.reads is None:
        raise ValueError('it reads no batch')
    found: dict[str, str] = {}
    why: list[str] = []
    for name, info in source.reads.model_fields.items():
        (tp,) = _shape(info).referenced
        outputs = [f.output for f in outputs_fitting(spec, tp) if not f.element]
        if len(outputs) == 1:
            found[name] = outputs[0]
        elif not outputs:
            why.append(
                f'no output of {spec.name} fits {name}, which accepts '
                f'{field_types.type_name(tp)}'
            )
        else:
            why.append(
                f'the outputs {", ".join(outputs)} of {spec.name} each fit {name}: '
                'give one of them a type of its own'
            )
    if why:
        raise ValueError('; '.join(why))
    return found


def can_read(source: RowSource, spec: WorkflowSpec[Any, Any]) -> bool:
    """Whether ``source`` can read a batch of ``spec`` (:func:`outputs_read`)."""
    try:
        outputs_read(source, spec)
    except ValueError:
        return False
    return True


def read_of(results: pd.DataFrame, outputs: Mapping[str, str]) -> pd.DataFrame:
    """
    What a :data:`RowFunction` receives of a batch, from its results as
    :func:`~.frames.with_results` returns them: a row per row whose status is
    ``done``, by key, with a cell per item of ``outputs``
    (:func:`outputs_read`) that refers to that output of the row's record::

        #        iofq
        # key
        # 70001  r1.iofq
        # 70004  r4.iofq
    """
    # Status done means reduced with the batch's present settings, so the rows
    # read, such as a sample and its can, share those settings.
    done = results[results['status'] == 'done']
    index = pd.Index(done.index, name=KEY, dtype='string')
    cells = {
        name: pd.array(
            [str(OutputRef(record=r, output=output)) for r in done['record']],
            dtype='string',
        )
        for name, output in outputs.items()
    }
    return pd.DataFrame(cells, index=index)


def rows_of(
    client: Client, source: RowSource, read: pd.DataFrame | None = None
) -> pd.DataFrame:
    """
    The rows that ``source`` makes from the files listed now, and from
    ``read`` (:func:`read_of`) if it reads a batch, with the dtypes of its
    fields (:func:`~.table.typed`).

    Raises ``ValueError`` if the rows cannot be a table or have a column that
    is no field, and if ``read`` is given for a source that reads no batch or
    the reverse.
    """
    if (read is None) != (source.reads is None):
        raise ValueError('give what is read exactly for a source that reads a batch')
    refs = client.files.list(source.selector or Selector())
    listed = dict(zip(refs, client.files.metadata(refs), strict=True))
    tables = [files_table(listed, source.metadata)]
    if read is not None:
        tables.append(read)
    frame = source.rows(*tables)
    fields = source._row.model_fields
    if extra := [c for c in frame.columns if c not in fields]:
        raise ValueError(
            f'the columns {", ".join(map(str, extra))} are no fields of '
            f'{source.fills.__name__} or {source.notes.__name__}: add them to '
            'one of them, or leave them out'
        )
    empty = {
        name: pd.Series(None, index=frame.index, dtype=object)
        for name in fields
        if name not in frame.columns
    }
    return typed(frame.assign(**empty), source._row)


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
