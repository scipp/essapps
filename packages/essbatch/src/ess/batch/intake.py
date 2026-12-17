# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Rows of a row source into a batch, and which batches follow.

:class:`Intake` stores one entry of the definitions (:mod:`.definition`) for
each batch made from a source::

    source      the source, the keys seen, whether the batch follows, and the
                label of each batch that the source reads, by its name there

:meth:`Intake.step` is one step of Follow on each batch that follows, a
batch after every batch that its source reads. A step adds rows
(``table.json``), stores the keys seen (``source.json``), then reduces.

A process that stops between ``table.json`` and ``source.json`` leaves rows
whose keys are not seen yet. The next step sees them: it sees every key of the
source that the batch table has. The order of the writes of
:meth:`Intake.create` is in the guide, "What is stored on disk". ``Intake``
has no timer and no lock: whoever serves owns both.

Guide: ``packages/essbatch/docs/batch.md``, "From a row source" and "Follow".
Decision: ``docs/developer/adr/0013-follow-adds-the-rows-not-considered.md``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

import pandas as pd
from pydantic import BaseModel

from ess.apps.errors import Stopped, error_text

from . import auto
from .auto import Step
from .definition import SOURCE, DefinitionStore, DefinitionWriteError, SourceEntry
from .manager import BatchManager
from .reduction import Batch
from .source import (
    Range,
    RowSource,
    complete,
    outputs_read,
    read_of,
    rows_of,
    unfit,
    unreadable,
)
from .state import RowStatus
from .table import KEY, data_of, dtypes, fitted_rows, typed, with_columns


def not_registered(name: str, registered: Iterable[str]) -> str:
    """Why the source ``name`` is rejected: it is none of ``registered``."""
    names = ', '.join(registered) or 'none'
    return f'the source {name} is not registered; registered: {names}'


def step_failure(error: Exception) -> str:
    """
    What a person reads of a step of Follow (:meth:`Intake.step`) that raised
    ``error``: ``Follow could not step: `` and what
    :func:`~ess.apps.errors.error_text` returns for it.
    """
    return f'Follow could not step: {error_text(error)}'


def _check_chosen(chosen: pd.DataFrame, arrived: pd.DataFrame) -> None:
    """Raise ``ValueError`` unless ``chosen`` is a frame of keys of ``arrived``."""
    if not isinstance(chosen, pd.DataFrame):
        raise ValueError(f'choose gives a {type(chosen).__name__}, not a frame')
    if rows := [k for k in chosen.index if k not in arrived.index]:
        raise ValueError(f'choose gives rows {rows} that the source does not')


@dataclass
class _Sourced:
    """
    A batch made from a row source, for one call of :class:`Intake`: its
    ``source.json`` as read at the call, and how to list its source.
    """

    label: str
    entry: SourceEntry
    batch: Batch
    rows: Callable[[], pd.DataFrame]
    definitions: DefinitionStore

    @contextmanager
    def _named(self) -> Iterator[None]:
        """Name the source in a ``ValueError`` raised for its rows."""
        try:
            yield
        except ValueError as error:
            raise ValueError(
                f'the source {self.entry.row_source}: {error_text(error)}'
            ) from error

    def listed(self) -> tuple[pd.DataFrame, pd.Series]:
        """The rows that the source makes now, and whether each is incomplete."""
        with self._named():
            given = self.rows()
            return given, ~complete(given, self.batch.source_columns)

    def mark_seen(self, seen_keys: frozenset[str]) -> None:
        """Store ``seen_keys``, if they changed."""
        if seen_keys != self.entry.seen_keys:
            entry = replace(self.entry, seen_keys=seen_keys)
            SOURCE.save(self.definitions, self.label, entry)
            self.entry = entry

    def step(self) -> Step:
        """One step of Follow. The keys seen are stored before a row is reduced."""
        with self._named():
            added = auto.add(self.batch, self.rows(), self.entry.seen_keys)
        self.mark_seen(added.seen_keys)
        return auto.reduce(self.batch, added)


class Intake:
    """
    Brings the rows of row sources into the batches of ``manager``, and stores
    which batches follow. It raises as ``batch.md``, "Errors", states.

    Parameters
    ----------
    manager:
        The batches.
    sources:
        The row sources that a batch can be made with, by name.
    """

    def __init__(
        self, manager: BatchManager, *, sources: Mapping[str, RowSource]
    ) -> None:
        self.manager = manager
        self.sources = sources
        # The batches that follow, as read when the manager had this revision.
        self._read: tuple[int, tuple[str, ...]] | None = None

    @property
    def following(self) -> tuple[str, ...]:
        """
        The labels of the batches that follow, in the order that :meth:`step`
        steps them: a batch after every batch that its source reads, else
        by label. It is read from the definitions again only when
        :attr:`.manager.BatchManager.revision` moved, or after :meth:`follow`
        or :meth:`stop`.
        """
        revision = self.manager.revision
        if self._read is None or self._read[0] != revision:
            self._read = (revision, self._kept_following())
        return self._read[1]

    def _kept_following(self) -> tuple[str, ...]:
        """The labels whose readable ``source.json`` states that they follow."""
        reads: dict[str, Collection[str]] = {}
        for label in self.manager.headers():
            with suppress(ValueError):
                if (made := self._from(label)) is not None and made.follows:
                    reads[label] = tuple(made.upstream.values())
        return _upstream_first(reads)

    def _write_follows(self, label: str, follows: bool) -> None:
        """Write whether the batch of ``label`` follows."""
        made = replace(self._made(label), follows=follows)
        self._read = None  # also if the write raises: read what it left
        SOURCE.save(self.manager.definitions, label, made)

    def stop(self, label: str) -> None:
        """
        End Follow on the batch of ``label``. Nothing is done if it does not
        follow. Raises :class:`~.definition.DefinitionWriteError` if the
        definitions reject the write.
        """
        if label in self.following:
            self._write_follows(label, False)

    def follow(self, label: str) -> None:
        """
        Let the batch of ``label`` follow. Nothing is done if it follows
        already. The other batches that follow go on.

        Raises ``KeyError`` if no batch has the label, and ``ValueError`` if
        it was not made from a source or its source is not registered.
        Raises :class:`~.definition.DefinitionWriteError` if the definitions
        reject the write.
        """
        self._source(self._made(label).row_source)
        if label not in self.following:
            self._write_follows(label, True)

    def _source(self, name: str) -> RowSource:
        """The source registered as ``name``; ``ValueError`` if none is."""
        if name not in self.sources:
            raise ValueError(not_registered(name, self.sources))
        return self.sources[name]

    def _listing(
        self, source: str, upstream: Mapping[str, str] | None
    ) -> Callable[[], pd.DataFrame]:
        """
        A function that lists the rows that the source registered as
        ``source`` makes then, from the files and the batches of ``upstream``.
        Raises ``ValueError`` now if no source is registered so, or
        ``upstream`` does not fit it (:meth:`_upstream`).
        """
        found = self._source(source)
        client = self.manager.client
        read = self._upstream(source, found, upstream or {})
        # Listed when called, not now: the files and the batches change between steps.
        return lambda: rows_of(
            client, found, {name: _read_of(batch) for name, batch in read.items()}
        )

    def _upstream(
        self, source: str, found: RowSource, upstream: Mapping[str, str]
    ) -> dict[str, _Read]:
        """
        By name of each batch that the registered source ``source`` reads,
        the batch of its label in ``upstream`` and how it is read.

        Raises ``ValueError`` if ``upstream`` has a name that the source does
        not read as a batch or lacks one that it does, if a label has no
        batch, or if the source cannot read a batch
        (:func:`~.source.unreadable`).
        """
        batches = found.batches_read
        for name, label in upstream.items():
            if name not in batches:
                said = (
                    f'the source {source} reads no batch as {name}, so it cannot '
                    f'read {label}'
                )
                if batches:
                    said += f'; it reads a batch as {", ".join(batches)}'
                raise ValueError(said)
        read: dict[str, _Read] = {}
        for name, model in batches.items():
            if name not in upstream:
                raise ValueError(
                    f'the source {source} reads a batch as {name}: give its label'
                )
            label = upstream[name]
            if label not in self.manager.headers():
                raise ValueError(
                    f'the source {source} reads {label} as {name}, and no batch '
                    f'has the label {label}'
                )
            batch = self.manager.batch(label)
            if why := unreadable(model, batch.spec, batch.table().columns):
                raise ValueError(
                    f'the source {source} cannot read the batch {label} as {name}: '
                    f'{"; ".join(why)}'
                )
            read[name] = _Read(
                batch,
                self.manager.headers()[label].title,
                model,
                outputs_read(model, batch.spec),
                found.statuses_read[name],
            )
        return read

    def rows_of(
        self, source: str, upstream: Mapping[str, str] | None = None
    ) -> pd.DataFrame:
        """
        The rows that the source registered as ``source`` makes now
        (:func:`~.source.rows_of`), from the files and from the batches of
        ``upstream``: the label of each batch that the source reads, by its
        name in :attr:`~.source.RowSource.reads`. Raises ``ValueError`` if no
        source is registered so, or ``upstream`` does not fit it.
        """
        return self._listing(source, upstream)()

    def marked(
        self,
        source: str,
        choose: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
        upstream: Mapping[str, str] | None = None,
    ) -> pd.DataFrame:
        """
        The rows that the source registered as ``source`` makes now
        (:meth:`rows_of` with ``upstream``), with a column ``incomplete``,
        whether the row is incomplete, and a column ``taken``, whether
        :meth:`create` adds it with ``choose``, such as
        ``Range(first='60339')`` (:class:`~.source.Range`); every complete row
        if not given. Raises ``ValueError`` as :meth:`rows_of`, and what
        ``choose`` raises.
        """
        found = self._source(source)
        given = self.rows_of(source, upstream)
        incomplete = ~complete(given, found.source_columns)
        arrived = given[~incomplete]
        taken = arrived.index if choose is None else choose(arrived).index
        return given.assign(incomplete=incomplete, taken=given.index.isin(taken))

    def create(
        self,
        spec: str,
        *,
        title: str,
        source: str,
        choose: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
        follow: bool = False,
        parameter_columns: Collection[str] = (),
        description: str = '',
        settings: Mapping[str, Any] | None = None,
        label: str | None = None,
        upstream: Mapping[str, str] | None = None,
    ) -> Batch:
        """
        Make a batch from the rows of ``source`` with the manager
        (:meth:`~.manager.BatchManager.create`), and store the keys seen;
        its ``Batch``. The source is listed once::

            given = rows_of(client, source)  # and the batches of upstream
            arrived = given[complete]        # a value in each of source.source_columns
            rows = arrived if choose is None else choose(arrived)
            rows[note] = empty               # each note that the source leaves out
            seen_keys = arrived.index       # the rows taken and those left out

        The label, the spec, the source, whether the source can fill the spec, and
        ``upstream`` are checked before the source is listed. Nothing is
        written if a check fails. The order of the writes: ``batch.md``,
        "What is stored on disk".

        Parameters
        ----------
        spec, title, parameter_columns, description, settings, label:
            As :meth:`~.manager.BatchManager.create` accepts them.
        source:
            The name of a registered source.
        choose:
            Makes the batch table from ``arrived``: a function that returns some
            of its rows, with any columns, such as
            ``lambda arrived: arrived[arrived.run >= 60339]``, or a
            :class:`~.source.Range`. All of ``arrived`` if not given.
        follow:
            Whether the batch follows from its making.
        upstream:
            The label of each batch that the source reads, by its name in
            :attr:`~.source.RowSource.reads`; stored, so that every later
            listing of the source reads those batches.

        Raises
        ------
        ValueError
            If ``follow`` is given with a ``last`` of a
            :class:`~.source.Range`; if no source ``source`` is registered;
            if the source cannot fill a batch of the spec
            (:func:`~.source.unfit`); if
            ``choose`` returns a row that the source did not; if ``upstream``
            has a name that the source does not read as a batch or lacks one
            that it does, has a label without a batch, or has a batch that the
            source cannot read (:func:`~.source.unreadable`); and as
            :meth:`~.manager.BatchManager.create` raises.
        DefinitionWriteError
            If the definitions reject a write. The batch is removed again.
        """
        if follow and isinstance(choose, Range) and choose.last is not None:
            raise ValueError(
                'a batch that follows takes every row that arrives later, '
                'so it has no last row'
            )
        # Checked before the source is listed, which may be slow or raise.
        self.manager.check(spec, title=title, label=label)
        found = self._source(source)
        if why := unfit(found, self.manager.spec_named(spec)):
            raise ValueError(
                f'the source {source} cannot fill a batch of {spec}: {"; ".join(why)}'
            )
        given = self._listing(source, upstream)()
        arrived = given[complete(given, found.source_columns)]
        rows = arrived if choose is None else choose(arrived)
        _check_chosen(rows, arrived)
        # A note that the row function leaves out is the person's: empty to start.
        left_out = {n: d for n, d in dtypes(found.notes).items() if n not in given}
        rows = with_columns(rows, {**rows.dtypes, **left_out})
        batch = self.manager.create(
            spec,
            title=title,
            table=rows,
            source_columns=found.source_columns,
            parameter_columns=parameter_columns,
            description=description,
            settings=settings,
            label=label,
        )
        made = SourceEntry(
            source,
            frozenset(arrived.index),
            follows=follow,
            upstream={name: (upstream or {})[name] for name in found.batches_read},
        )
        try:
            SOURCE.save(self.manager.definitions, batch.label, made)
        except DefinitionWriteError:
            with suppress(DefinitionWriteError):  # the first error is what to say
                self.manager.remove(batch.label)
            raise
        finally:
            # A read of following between create and the save above cached
            # the new revision without this batch.
            self._read = None
        return batch

    def _from(self, label: str) -> SourceEntry | None:
        """The ``source.json`` of ``label``, or ``None``; ``KeyError`` if no batch."""
        if label not in self.manager.headers():
            raise KeyError(label)
        return SOURCE.load(self.manager.definitions, label)

    def _made(self, label: str) -> SourceEntry:
        """:meth:`_from`, with ``ValueError`` for a batch made without a source."""
        if (made := self._from(label)) is None:
            raise ValueError(f'{label} was not made from a row source')
        return made

    def row_source(self, label: str) -> str | None:
        """
        The name of the source that the batch of ``label`` was made from,
        ``None`` if it was made without one. Raises ``KeyError`` if no batch
        has the label.
        """
        made = self._from(label)
        return None if made is None else made.row_source

    def upstream(self, label: str) -> dict[str, str]:
        """
        The label of each batch that the source of the batch of ``label``
        reads, by its name in :attr:`~.source.RowSource.reads`; empty if its
        source reads no batch or it was made without a source. Raises
        ``KeyError`` if no batch has the label.
        """
        made = self._from(label)
        return {} if made is None else dict(made.upstream)

    def chosen_by(self, label: str) -> dict[str, str]:
        """
        :attr:`~.source.RowSource.chosen_by` of the source of the batch of
        ``label``; empty if it was made without a source or its source is not
        registered. Raises ``KeyError`` if no batch has the label.
        """
        source = self.sources.get(self.row_source(label) or '')
        return {} if source is None else source.chosen_by

    def step(self) -> dict[str, Step | Exception]:
        """
        One step of Follow (:func:`~.auto.step`) on each batch that follows,
        in the order of :attr:`following`, each storing its keys seen; by
        label, the :class:`~.auto.Step`, or the exception that the step raised.

        A step that raises does not keep the next batch from its step. Its
        exception is ``ValueError`` if the source of the batch is not
        registered, if a batch that it reads is removed or cannot be read,
        if the source raises ``ValueError``, or if the batch rejects a row
        that the source makes; the message names the source, the row and the
        column. Else it is what the step raised.
        :class:`~ess.apps.errors.Stopped` is raised, since no step can work on
        a workspace that stopped.
        """
        done: dict[str, Step | Exception] = {}
        for label in self.following:
            try:
                done[label] = self._sourced(label).step()
            except Stopped:  # noqa: PERF203
                raise
            except Exception as error:  # code of the application
                done[label] = error
        return done

    def _sourced(self, label: str) -> _Sourced:
        """
        The batch of ``label`` with its source. Raises ``KeyError`` if no batch
        has the label, and ``ValueError`` if it was not made from a source, or
        as :meth:`_listing` raises.
        """
        made = self._made(label)
        rows = self._listing(made.row_source, made.upstream)
        batch = self.manager.batch(label)
        return _Sourced(label, made, batch, rows, self.manager.definitions)

    def available_rows(self, label: str) -> pd.DataFrame:
        """
        The rows that the source of the batch of ``label`` makes now and its
        batch table lacks, with the columns of the source and a boolean column
        ``incomplete``, true if a cell of :attr:`~.reduction.Batch.source_columns` is
        empty. A column of the source named ``incomplete`` is replaced.

        Raises ``KeyError`` if no batch has the label, and ``ValueError`` if
        it was not made from a source, if its source is not registered, or
        raises ``ValueError``, or no longer makes a source column of the batch
        (:func:`~.source.complete`), or if a batch that the source reads is
        removed or cannot be read.
        """
        sourced = self._sourced(label)
        given, incomplete = sourced.listed()
        return given.assign(incomplete=incomplete)[
            ~given.index.isin(sourced.batch.table().index)
        ]

    def changed_rows(self, label: str) -> pd.DataFrame:
        """
        The rows of the batch of ``label`` that its source makes now with
        another cell in a column of the batch table, as :meth:`available_rows`
        lists rows, and a column ``changed``: those columns, comma-separated.
        Pass their keys to ``add_rows(label, keys, replace=True)``. Raises as
        :meth:`available_rows`.
        """
        sourced = self._sourced(label)
        given, incomplete = sourced.listed()
        changed = _changed(sourced.batch, given)
        return given.assign(
            incomplete=incomplete,
            changed=pd.Series(changed, dtype='string').reindex(given.index),
        ).loc[list(changed)]

    def add_rows(
        self, label: str, keys: Iterable[str], *, replace: bool = False
    ) -> None:
        """
        Add the rows of ``keys`` to the batch of ``label``, as its source
        makes them now, with the columns of its batch table; then mark
        them seen. A seen key may be added.

        With ``replace``, each key is a row of the batch table already, and
        its cells at the columns that the source makes are set as the source
        makes them now. Its other cells stay.

        Raises ``KeyError`` if no batch has the label; ``ValueError`` as
        :meth:`available_rows`, if the source makes no row of a key, or if its
        batch table has a row of a key. With ``replace``, raises
        ``ValueError`` instead if the batch table lacks a row of a key, or if
        the source makes a row of a key incomplete.
        """
        sourced = self._sourced(label)
        batch, source = sourced.batch, sourced.entry.row_source
        given, incomplete = sourced.listed()
        keys = list(keys)
        if unknown := [k for k in keys if k not in given.index]:
            raise ValueError(f'the source {source} makes no rows {unknown}')
        table = batch.table()
        if replace:
            if absent := [k for k in keys if k not in table.index]:
                raise ValueError(f'the batch has no rows {absent} to replace')
            if gaps := [k for k in keys if incomplete[k]]:
                raise ValueError(_incomplete(source, given.loc[gaps], batch))
            batch.set_table(_with_cells(table, given.loc[keys]))
        else:
            if held := [k for k in keys if k in table.index]:
                raise ValueError(f'rows {held} are in the batch already')
            added = with_columns(fitted_rows(given.loc[keys], table), table.dtypes)
            batch.set_table(pd.concat([table, added]))
        sourced.mark_seen(sourced.entry.seen_keys | set(keys))


class _Read(NamedTuple):
    """
    A batch that a source reads, its title, the model it is read as, the
    output read for each field of the model that reads one
    (:func:`~.source.outputs_read`), and the statuses of the rows whose
    results are read.
    """

    batch: Batch
    title: str
    model: type[BaseModel]
    outputs: dict[str, str]
    statuses: tuple[RowStatus, ...]


def _read_of(read: _Read) -> pd.DataFrame:
    """What a row function receives of a batch (:func:`~.source.read_of`)."""
    batch = read.batch
    records: dict[str, str] = {}
    if read.outputs:
        # The rows of the statuses that the source reads. With only done, the
        # rows read, such as a sample and its can, share the batch's present
        # settings.
        records = {
            key: state.record.id
            for key, state in batch.shown()[0].items()
            if state.status in read.statuses and state.record is not None
        }
    try:
        frame = read_of(read.model, batch.table(), read.outputs, records)
    except ValueError as error:
        raise ValueError(f'the batch {batch.label}: {error}') from None
    frame.attrs['title'] = read.title
    return frame


def _upstream_first(reads: Mapping[str, Collection[str]]) -> tuple[str, ...]:
    """
    The keys of ``reads`` in their order, except that a key comes after each
    key that it maps to. Raises ``ValueError`` if keys map to each other in a
    cycle.
    """
    ordered: dict[str, None] = {}

    def visit(label: str, path: tuple[str, ...]) -> None:
        if label in path:
            cycle = ' -> '.join((*path[path.index(label) :], label))
            raise ValueError(f'the batches read each other in a cycle: {cycle}')
        if label not in ordered:
            for read in reads[label]:
                if read in reads:
                    visit(read, (*path, label))
            ordered[label] = None

    for label in reads:
        visit(label, ())
    return tuple(ordered)


def _changed(batch: Batch, given: pd.DataFrame) -> dict[str, str]:
    """
    By key of a row of ``batch`` and of ``given``, the columns of its batch
    table at which ``given`` has another cell, comma-separated; rows without
    such a column are left out.
    """
    table = batch.table()
    keys = [k for k in table.index if k in given.index]
    columns = [c for c in table.columns if c in given.columns]
    given = fitted_rows(given.loc[keys, columns], table)
    now = data_of(typed(given, batch.spec.params))['data']
    was = data_of(table.loc[keys, columns])['data']
    differ = {
        n[KEY]: ', '.join(c for c in columns if n[c] != w[c])
        for n, w in zip(now, was, strict=True)
    }
    return {k: names for k, names in differ.items() if names}


def _with_cells(table: pd.DataFrame, rows: pd.DataFrame) -> pd.DataFrame:
    """
    Set the cells of ``rows`` in ``table`` at the columns both have, as
    :func:`~.table.fitted_rows` fits them; ``table``.
    """
    rows = fitted_rows(rows, table)
    for c in [c for c in table.columns if c in rows.columns]:
        given = dict(zip(rows.index, rows[c].tolist(), strict=True))
        kept = zip(table.index, table[c].tolist(), strict=True)
        cells = [given.get(k, v) for k, v in kept]
        table[c] = pd.Series(cells, index=table.index, dtype=object)
    return table


def _incomplete(source: str, rows: pd.DataFrame, batch: Batch) -> str:
    """Why rows of ``source`` that lack a source column of ``batch`` do not replace."""
    empty = rows[sorted(batch.source_columns)].isna()
    lacked = [
        f'{key} has no {", ".join(empty.columns[e.to_numpy()])}'
        for key, e in empty.iterrows()
    ]
    return (
        f'the source {source} makes these rows incomplete now, so nothing is '
        f'replaced: {"; ".join(lacked)}'
    )
