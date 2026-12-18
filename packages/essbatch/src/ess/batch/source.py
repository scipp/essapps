# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Row sources: code of an application that makes rows of a batch table from
the tables that it reads: the files table, and batches.

A source links to specs in two relations: each field of its ``fills`` to the
parameter of a spec with the same name, if its cells fill that parameter
(:func:`unfit`), and each field typed ``Referenced[T]`` of a model in its
``reads`` to the one output of the spec of the batch read whose type fits it
(:func:`outputs_read`). :func:`rows_of` makes the rows from a frame per table
read: the files table (:func:`files_table`), or what the row function
receives of a batch (:func:`read_of`).

Guide: ``packages/essbatch/docs/batch.md``, "Writing a row source".
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from functools import cached_property
from keyword import iskeyword
from types import MappingProxyType
from typing import Any

import pandas as pd
from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo

from ess.apps.client import Client
from ess.apps.files import Selector, offered
from ess.spec import FileRef, OutputRef, WorkflowSpec, field_types, outputs_fitting
from ess.spec.field_types import FieldShape, FileKind, List

from .state import RowStatus
from .table import dtypes, fitted, typed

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


type RowFunction = Callable[..., pd.DataFrame]
"""
A function from the tables that a source reads to its rows.

It receives a frame per table of :attr:`RowSource.reads`, as the keyword
argument of that name: the files table (:func:`files_table`), or the rows of
a batch (:func:`read_of`). Where :class:`~.intake.Intake` lists the source,
the frame of a batch has its title as ``attrs['title']``. It returns the key
of each row as index, as text, and a column per field of
:attr:`RowSource.fills` and :attr:`RowSource.notes`.
A field of ``fills`` without a column is an empty column. A field of
``notes`` without a column is a note of the person; guide:
``packages/essbatch/docs/batch.md``, "Writing a row source".
"""


class NoNotes(BaseModel):
    """The notes of a source without notes."""


@dataclass(frozen=True)
class FilesTable:
    """The files table as a table that a row source reads (:func:`files_table`)."""

    metadata: tuple[str, ...] = ()
    """The fields of the metadata of a file, each a column."""
    selector: Selector | None = None
    """The files that are the rows. Raw files if ``None``."""


@dataclass(frozen=True)
class FromBatch:
    """
    A model of what a row source reads of a batch, and the statuses of the
    rows whose results it reads.

    A field typed ``Referenced[T]`` refers to the result of a row with one
    of ``statuses``, and is empty for the other rows. A model in
    :attr:`RowSource.reads` without this wrapper reads the results of the
    rows with status ``done``.
    """

    model: type[BaseModel]
    statuses: tuple[RowStatus, ...] = ('done',)


@dataclass(frozen=True)
class Linked:
    """
    A column of a batch read, shown on the page of a batch through the rows
    that the cell at the parameter ``at`` links to (:attr:`RowSource.shows`).

    Parameters
    ----------
    read:
        The name of the batch in :attr:`RowSource.reads`.
    column:
        A column of the batch table of that batch.
    at:
        A field of :attr:`RowSource.fills` of files or outputs, or a list of
        them, whose cells refer to the files or results of rows of that batch.
    """

    read: str
    column: str
    at: str


@dataclass(frozen=True)
class RowSource:
    """
    A :data:`RowFunction`, the models of its rows, and the tables it reads.

    Parameters
    ----------
    rows:
        Has a parameter per name of ``reads``.
    fills:
        The source columns: the parameters that a row fills, of the specs
        that the source can fill (:func:`unfit`). A row is complete once it has
        a value in each.
    notes:
        The other columns of a row, such as a name; never part of a request.
    reads:
        The tables that ``rows`` receives, by the name of its parameter: a
        :class:`FilesTable`, or a model of what it receives of each row of a
        batch, alone or in a :class:`FromBatch`. A field of the model typed
        ``Referenced[T]`` reads the output of the spec of the batch whose type
        fits (:func:`outputs_read`). A field of any other type reads the column
        of the batch table with its name; one with a default has its default
        where the batch table lacks the column. Which batch is read is chosen when
        a batch is made from the source (:meth:`~.intake.Intake.create`).
    shows:
        The columns that the page of a batch made from the source shows from
        the rows it links to in a batch read, by the name of the column
        shown. Guide: ``packages/essbatch/docs/batch.md``, "Showing a column
        of a batch read".
    description:
        For a person: what a row is and how ``rows`` pairs the files.
        ``essbatch sources`` shows it.

    Raises
    ------
    ValueError
        If a field of ``fills`` is typed ``| None``, a field is in ``fills``
        and in ``notes``, a column cannot be typed (:func:`~.table.dtypes`),
        ``reads`` is empty or has a name that cannot be a parameter, a model
        in ``reads`` has no field or a field that a column cannot type, the
        parameters of ``rows`` are not the names of ``reads``, or a column of
        ``shows`` has the name of a field of ``fills`` or ``notes``, a ``read``
        that is not a batch of ``reads``, or an ``at`` that is no field of
        ``fills`` of files or outputs.
    """

    rows: RowFunction
    _: KW_ONLY
    fills: type[BaseModel]
    notes: type[BaseModel] = NoNotes
    reads: Mapping[str, FilesTable | FromBatch | type[BaseModel]]
    shows: Mapping[str, Linked] = MappingProxyType({})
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
        if not self.reads:
            raise ValueError(
                'reads is empty: state each table that rows receives, such as '
                "reads={'files': FilesTable()}"
            )
        for name in self.reads:
            if not name.isidentifier() or iskeyword(name):
                raise ValueError(
                    f'reads: {name!r} cannot be a parameter of rows: use a name '
                    "such as 'files'"
                )
        for model in self.batches_read.values():
            _check_read(model)
        for name, linked in self.shows.items():
            _check_shown(self, name, linked)
        parameters = inspect.signature(self.rows).parameters.values()
        if not any(p.kind is p.VAR_KEYWORD for p in parameters):
            named = [p.name for p in parameters if p.kind is not p.VAR_POSITIONAL]
            if set(named) != set(self.reads):
                raise ValueError(
                    f'rows has the parameters {", ".join(named) or "none"}, and '
                    f'reads states the tables {", ".join(self.reads)}: name each '
                    'parameter as its table in reads'
                )

    @property
    def source_columns(self) -> tuple[str, ...]:
        """The fields of :attr:`fills`."""
        return tuple(self.fills.model_fields)

    @property
    def batches_read(self) -> dict[str, type[BaseModel]]:
        """The models of :attr:`reads` that read a batch, by name."""
        return {name: read.model for name, read in self._from_batches.items()}

    @property
    def statuses_read(self) -> dict[str, tuple[RowStatus, ...]]:
        """
        By name of each batch read, the statuses of the rows whose results
        the source reads (:class:`FromBatch`).
        """
        return {name: read.statuses for name, read in self._from_batches.items()}

    @property
    def _from_batches(self) -> dict[str, FromBatch]:
        """Each table of :attr:`reads` that is a batch, as a :class:`FromBatch`."""
        return {
            name: read if isinstance(read, FromBatch) else FromBatch(read)
            for name, read in self.reads.items()
            if not isinstance(read, FilesTable)
        }

    @cached_property
    def _row(self) -> type[BaseModel]:
        """The columns of a row with their types: ``fills`` and ``notes``."""
        return create_model('Row', __base__=(self.fills, self.notes))


def _shape(info: FieldInfo) -> FieldShape:
    return field_types.shape(info.annotation, field_types.field_metadata(info))


def _check_shown(source: RowSource, name: str, linked: Linked) -> None:
    """Raise ``ValueError`` unless ``source`` can show ``linked`` as ``name``."""
    if name in source._row.model_fields:
        raise ValueError(
            f'shows: {name} is a field of {source.fills.__name__} or '
            f'{source.notes.__name__}; a column shown has a name of its own'
        )
    if linked.read not in source.batches_read:
        raise ValueError(
            f'shows: {name} is shown from {linked.read!r}, which is no batch of '
            'reads: name a batch that the source reads'
        )
    if linked.at not in source.fills.model_fields:
        raise ValueError(
            f'shows: {name} is shown through {linked.at!r}, which is no field of '
            f'{source.fills.__name__}'
        )
    cell = _cell(_shape(source.fills.model_fields[linked.at]))
    if not (isinstance(cell.inline, FileKind) or cell.referenced):
        raise ValueError(
            f'shows: {name} is shown through {linked.at!r}, which holds no file '
            'and no output, so it links to no row: name a field of files or '
            'outputs'
        )


def _check_read(model: type[BaseModel]) -> None:
    """Raise ``ValueError`` unless ``model`` can state what is read of a batch."""
    if not model.model_fields:
        raise ValueError(f'{model.__name__} has no field, so it reads nothing')
    for name, info in model.model_fields.items():
        try:
            _shape(info)
        except ValueError as error:  # noqa: PERF203
            raise ValueError(f'{model.__name__}.{name}: {error}') from None
    try:
        dtypes(model)
    except ValueError as error:
        raise ValueError(f'{model.__name__}: {error}') from None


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


def _output_types(model: type[BaseModel]) -> dict[str, Any]:
    """By field of ``model`` typed ``Referenced[T]``, its ``T``."""
    shapes = {name: _shape(info) for name, info in model.model_fields.items()}
    return {
        name: field.referenced[0]
        for name, field in shapes.items()
        if field.reference_only and len(field.referenced) == 1
    }


def columns_read(model: type[BaseModel]) -> tuple[str, ...]:
    """
    The fields of ``model``, which states what is read of a batch
    (:attr:`RowSource.reads`), that read a column of the batch table: those
    not typed ``Referenced[T]``.
    """
    outputs = _output_types(model)
    return tuple(name for name in model.model_fields if name not in outputs)


def _outputs(
    model: type[BaseModel], spec: WorkflowSpec[Any, Any]
) -> tuple[dict[str, str], list[str]]:
    """
    By field of ``model`` typed ``Referenced[T]``, the one whole output of
    ``spec`` whose type fits it, and why each other such field has none.
    """
    found: dict[str, str] = {}
    why: list[str] = []
    for name, tp in _output_types(model).items():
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
    return found, why


def outputs_read(
    model: type[BaseModel], spec: WorkflowSpec[Any, Any]
) -> dict[str, str]:
    """
    By field of ``model`` typed ``Referenced[T]``, the output of ``spec`` that
    it reads of a batch: the one whole output whose type fits the field. Empty
    for a model without such a field.

    Raises ``ValueError`` if no output or several fit a field.
    """
    found, why = _outputs(model, spec)
    if why:
        raise ValueError('; '.join(why))
    return found


def _no_column(name: str) -> str:
    """Why a batch whose batch table lacks the column ``name`` cannot be read."""
    return (
        f'it has no column {name}: add the column to its batch table, or read '
        'another batch'
    )


def unreadable(
    model: type[BaseModel], spec: WorkflowSpec[Any, Any], columns: Collection[str]
) -> list[str]:
    """
    Why a batch of ``spec`` whose batch table has ``columns`` cannot be read
    as ``model``, a reason per field; empty if it can.

    A batch can be read if its batch table has each column of
    :func:`columns_read` whose field has no default, and its spec one output
    for each other field (:func:`outputs_read`).
    """
    lacking = [name for name in _required_columns(model) if name not in columns]
    return [*map(_no_column, lacking), *_outputs(model, spec)[1]]


def _required_columns(model: type[BaseModel]) -> list[str]:
    """The fields of :func:`columns_read` without a default."""
    fields = model.model_fields
    return [name for name in columns_read(model) if fields[name].is_required()]


def can_read(
    model: type[BaseModel], spec: WorkflowSpec[Any, Any], columns: Collection[str]
) -> bool:
    """
    Whether a batch of ``spec`` whose batch table has ``columns`` can be read
    as ``model`` (:func:`unreadable`).
    """
    return not unreadable(model, spec, columns)


def read_of(
    model: type[BaseModel],
    table: pd.DataFrame,
    outputs: Mapping[str, str] | None = None,
    records: Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """
    What a :data:`RowFunction` receives of a batch read as ``model``: a row
    per row of ``table``, the batch table, by key, and a column per field of
    ``model``, with the dtype of the field (:func:`~.table.dtypes`).

    A field of :func:`columns_read` has the cells of its column of ``table``,
    with a number as its text for a text field, and the text of a number as
    the number for a number field. A field with a default has its default
    where ``table`` lacks its column.
    Each other field refers to its output in ``outputs``
    (:func:`outputs_read`) of the record of the row, and is empty for a row
    without a record in ``records``, which holds the ID of the record of each
    row read, by key::

        read_of(Reads, table, {'iofq': 'iofq'}, {'70001': 'r1'})
        #        role    iofq
        # key
        # 70001  sample  r1.iofq
        # 70004  sample  <NA>

    Raises ``ValueError`` if ``table`` lacks a column read whose field has no
    default, or has a cell there that does not fit the type of its field.
    """
    outputs, records = outputs or {}, records or {}
    columns = columns_read(model)
    lacking = [name for name in _required_columns(model) if name not in table]
    if lacking:
        raise ValueError('; '.join(map(_no_column, lacking)))
    types = dtypes(model)
    fields = model.model_fields
    cells: dict[str, Any] = {
        name: fitted(table[name], types[name])
        if name in table
        else [fields[name].get_default(call_default_factory=True) for _ in table.index]
        for name in columns
    }
    for name in _output_types(model):
        cells[name] = [
            str(OutputRef(record=records[key], output=outputs[name]))
            if key in records
            else None
            for key in table.index
        ]
    frame = pd.DataFrame(cells, index=table.index, columns=list(model.model_fields))
    return typed(frame, model)


def rows_of(
    client: Client, source: RowSource, read: Mapping[str, pd.DataFrame] | None = None
) -> pd.DataFrame:
    """
    The rows that ``source`` makes from the files listed now and from
    ``read``, with the dtypes of its fields (:func:`~.table.typed`). A field
    of :attr:`RowSource.fills` that the row function leaves out is an empty
    column; a field of :attr:`RowSource.notes` that it leaves out has none.

    Parameters
    ----------
    read:
        What ``source`` receives of each batch that it reads
        (:func:`read_of`), by its name in :attr:`RowSource.reads`.

    Raises
    ------
    ValueError
        If the rows cannot be a table or have a column that is no field, if
        ``read`` lacks a batch that ``source`` reads, or has a name that
        ``source`` does not read as a batch.
    """
    read = read or {}
    batches = source.batches_read
    if lacking := [name for name in batches if name not in read]:
        raise ValueError(
            f'give what is read of {", ".join(lacking)}, which the source reads '
            'of a batch'
        )
    if extra := [name for name in read if name not in batches]:
        raise ValueError(f'the source reads no batch as {", ".join(extra)}')
    frames: dict[str, pd.DataFrame] = {}
    for name, table in source.reads.items():
        if isinstance(table, FilesTable):
            refs = client.files.list(table.selector or Selector())
            listed = dict(zip(refs, client.files.metadata(refs), strict=True))
            frames[name] = files_table(listed, table.metadata)
        else:
            frames[name] = read[name]
    frame = source.rows(**frames)
    fields = source._row.model_fields
    if extra := [c for c in frame.columns if c not in fields]:
        raise ValueError(
            f'the columns {", ".join(map(str, extra))} are no fields of '
            f'{source.fills.__name__} or {source.notes.__name__}: add them to '
            'one of them, or leave them out'
        )
    empty = {
        name: pd.Series(None, index=frame.index, dtype=object)
        for name in source.source_columns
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
