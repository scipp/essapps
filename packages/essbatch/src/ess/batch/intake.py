# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Rows of a row source into a batch, and which batches follow.

:class:`Intake` stores one entry of the definitions (:mod:`.definition`) for
each batch made from a source::

    source      the source, the keys seen, whether the batch follows, and the
                label of the batch whose results the source reads

:meth:`Intake.step` is one step of Follow on each batch that follows, a
batch after the batch whose results its source reads::

    made = SOURCE.load(definitions, label)                   # source.json
    source = sources[made.row_source]
    read = results(made.upstream)      # if source.reads, else no argument
    done = step(batch(label), lambda: rows_of(client, source, read), made.seen_keys)
    source.json = replace(made, seen_keys=done.seen_keys)  # after table.json
    # if the step raised: made.seen_keys | the keys of the batch table

A process that stops between ``table.json`` and ``source.json`` leaves rows
whose keys are not seen yet. The next step sees them: it sees every key of the
source that the batch table has. The order of the writes of
:meth:`Intake.create` is in the guide, "What is stored on disk". ``Intake``
has no timer and no lock: whoever serves owns both.

Guide: ``packages/essbatch/docs/batch.md``, "From a row source" and "Follow".
Decision: ``docs/developer/adr/0013-follow-adds-the-rows-not-considered.md``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import replace
from typing import Any, NamedTuple

import pandas as pd

from ess.apps.errors import Stopped, error_text
from ess.spec import WorkflowSpec

from . import auto, frames
from .auto import SourceError, Step
from .definition import SOURCE, DefinitionWriteError, SourceEntry
from .manager import BatchManager
from .reduction import Batch
from .source import Range, RowSource, complete, rows_of
from .table import KEY, data_of, typed


def fits(spec: WorkflowSpec[Any, Any], source: RowSource | None) -> bool:
    """
    Whether a batch of ``spec`` can be made with ``source``: whether each
    parameter that the source fills is a parameter of the spec. With no
    source, every spec fits.
    """
    return not _lacked(spec, source)


def _lacked(spec: WorkflowSpec[Any, Any], source: RowSource | None) -> list[str]:
    """The parameters that ``source`` fills and ``spec`` lacks."""
    source_columns = () if source is None else source.source_columns
    return [f for f in source_columns if f not in spec.params.model_fields]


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


class _Listed(NamedTuple):
    """The rows that the source of a batch makes now, and what they are read with."""

    made: SourceEntry
    batch: Batch
    given: pd.DataFrame
    incomplete: pd.Series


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
        steps them: a batch after the batch whose results its source reads,
        else by label. It is read from the definitions again only when
        :attr:`.manager.BatchManager.revision` moved, or after :meth:`follow`
        or :meth:`stop`.
        """
        revision = self.manager.revision
        if self._read is None or self._read[0] != revision:
            self._read = (revision, self._kept_following())
        return self._read[1]

    def _kept_following(self) -> tuple[str, ...]:
        """The labels whose readable ``source.json`` states that they follow."""
        upstream: dict[str, str | None] = {}
        for label in self.manager.headers():
            with suppress(ValueError):
                if (made := self._from(label)) is not None and made.follows:
                    upstream[label] = made.upstream
        return _upstream_first(upstream)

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

    def _listing(self, source: str, upstream: str | None) -> Callable[[], pd.DataFrame]:
        """
        A function that lists the rows that the source registered as
        ``source`` makes then, from the files and the results of the batch of
        ``upstream``. Raises ``ValueError`` now if no source is registered
        so, or ``upstream`` does not fit it (:meth:`_upstream`).
        """
        found = self._source(source)
        read = self._upstream(source, found, upstream)
        client = self.manager.client
        if read is None:
            return lambda: rows_of(client, found)
        # Read when the files are listed, not now: both change between steps.
        return lambda: rows_of(
            client, found, frames.with_results(read, read.shown()[0])
        )

    def _upstream(
        self, source: str, found: RowSource, upstream: str | None
    ) -> Batch | None:
        """
        The batch of ``upstream``, whose results the registered source
        ``source`` reads; ``None`` for a source that reads none. Raises
        ``ValueError`` if ``upstream`` is given for a source that reads none,
        is missing for one that reads one, has no batch, or has a batch of
        another spec than the source reads.
        """
        reads = found.reads
        if reads is None:
            if upstream is not None:
                raise ValueError(
                    f'the source {source} reads no batch, so it cannot read {upstream}'
                )
            return None
        if upstream is None:
            raise ValueError(
                f'the source {source} reads the results of a batch of the spec '
                f'{reads}: give its label'
            )
        if upstream not in self.manager.headers():
            raise ValueError(f'no batch has the label {upstream} to read')
        read = self.manager.batch(upstream)
        if read.spec.name != reads:
            raise ValueError(
                f'the batch {upstream} is of the spec {read.spec.name}; the '
                f'source {source} reads a batch of {reads}'
            )
        return read

    def rows_of(self, source: str, upstream: str | None = None) -> pd.DataFrame:
        """
        The rows that the source registered as ``source`` makes now
        (:func:`~.source.rows_of`), from the files and, for a source that
        reads a batch, from the results of the batch of ``upstream``. Raises
        ``ValueError`` if no source is registered so, or ``upstream`` does
        not fit it.
        """
        return self._listing(source, upstream)()

    def marked(
        self,
        source: str,
        choose: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
        upstream: str | None = None,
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
        upstream: str | None = None,
    ) -> Batch:
        """
        Make a batch from the rows of ``source`` with the manager
        (:meth:`~.manager.BatchManager.create`), and store the keys seen;
        its ``Batch``. The source is listed once::

            given = rows_of(client, source)  # and the results of upstream
            arrived = given[complete]        # a value in each of source.source_columns
            rows = arrived if choose is None else choose(arrived)
            seen_keys = arrived.index       # the rows taken and those left out

        The label, the spec, the source, whether the spec fits it, and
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
            For a source that reads a batch (:attr:`~.source.RowSource.reads`),
            the label of the batch it reads; stored, so that every later
            listing of the source reads that batch.

        Raises
        ------
        ValueError
            If ``follow`` is given with a ``last`` of a
            :class:`~.source.Range`; if no source ``source`` is registered;
            if the source fills a parameter that the spec lacks
            (:func:`fits`); if ``choose`` returns a row that the source did
            not; if ``upstream`` is given for a source that reads no batch,
            is missing for one that reads one, has no batch, or has a batch of
            another spec than the source reads; and as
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
        if not fits(bound := self.manager.spec_named(spec), found):
            lacked = _lacked(bound, found)
            named = f'{"parameter" if len(lacked) == 1 else "parameters"} '
            raise ValueError(
                f'the spec {spec} has no {named}{", ".join(lacked)}, which the '
                f'source {source} fills'
            )
        listing = self._listing(source, upstream)
        given = listing()
        arrived = given[complete(given, found.source_columns)]
        rows = arrived if choose is None else choose(arrived)
        _check_chosen(rows, arrived)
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
            source, frozenset(arrived.index), follows=follow, upstream=upstream
        )
        try:
            SOURCE.save(self.manager.definitions, batch.label, made)
        except DefinitionWriteError:
            with suppress(DefinitionWriteError):  # the first error is what to say
                self.manager.remove(batch.label)
            raise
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

    def step(self) -> dict[str, Step | Exception]:
        """
        One step of Follow (:func:`~.auto.step`) on each batch that follows,
        in the order of :attr:`following`, each storing its keys seen; by
        label, the :class:`~.auto.Step`, or the exception that the step raised.

        A step that raises does not keep the next batch from its step. Its
        exception is ``ValueError`` if the source of the batch is not
        registered, if the batch that it reads is removed, if the source
        raises ``ValueError``, or if the batch rejects a row that the source
        makes; the message names the source, the row and the column. Else it
        is what the step raised. :class:`~ess.apps.errors.Stopped` is raised,
        since no step can work on a workspace that stopped.
        """
        done: dict[str, Step | Exception] = {}
        for label in self.following:
            try:
                done[label] = self._step(label)
            except Stopped:  # noqa: PERF203
                raise
            except Exception as error:  # code of the application
                done[label] = error
        return done

    def _step(self, label: str) -> Step:
        """:meth:`step` on the batch of ``label``, raising its exception."""
        made = self._made(label)
        batch = self.manager.batch(label)
        listing = self._listing(made.row_source, made.upstream)
        try:
            done = auto.step(batch, listing, made.seen_keys)
        except SourceError as error:  # a defect of the code of the source
            raise ValueError(f'the source {made.row_source}: {error}') from error
        except BaseException:
            with suppress(
                DefinitionWriteError
            ):  # the exception of the step is what to say
                kept = made.seen_keys | set(batch.table().index)
                self._mark_seen(label, made, kept)
            raise
        self._mark_seen(label, made, done.seen_keys)
        return done

    def _listed(self, label: str) -> _Listed:
        """The source of ``label`` listed now. Raises as :meth:`available_rows`."""
        made = self._made(label)
        listing = self._listing(made.row_source, made.upstream)
        batch = self.manager.batch(label)
        try:
            given = listing()
            incomplete = ~complete(given, batch.source_columns)
        except ValueError as error:  # as step says it
            raise ValueError(
                f'the source {made.row_source}: {error_text(error)}'
            ) from error
        return _Listed(made, batch, given, incomplete)

    def available_rows(self, label: str) -> pd.DataFrame:
        """
        The rows that the source of the batch of ``label`` makes now and its
        batch table lacks, with the columns of the source and a boolean column
        ``incomplete``, true if a cell of :attr:`~.reduction.Batch.source_columns` is
        empty. A column of the source named ``incomplete`` is replaced.

        Raises ``KeyError`` if no batch has the label, and ``ValueError`` if
        it was not made from a source, if its source is not registered, or
        raises ``ValueError``, or no longer makes a source column of the batch
        (:func:`~.source.complete`), or if the batch that the source reads is
        removed.
        """
        _, batch, given, incomplete = self._listed(label)
        return given.assign(incomplete=incomplete)[
            ~given.index.isin(batch.table().index)
        ]

    def changed_rows(self, label: str) -> pd.DataFrame:
        """
        The rows of the batch of ``label`` that its source makes now with
        another cell in a column of the batch table, as :meth:`available_rows`
        lists rows, and a column ``changed``: those columns, comma-separated.
        Pass their keys to ``add_rows(label, keys, replace=True)``. Raises as
        :meth:`available_rows`.
        """
        _, batch, given, incomplete = self._listed(label)
        changed = _changed(batch, given)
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
        made, batch, given, incomplete = self._listed(label)
        keys = list(keys)
        if unknown := [k for k in keys if k not in given.index]:
            raise ValueError(f'the source {made.row_source} makes no rows {unknown}')
        table = batch.table()
        if replace:
            if absent := [k for k in keys if k not in table.index]:
                raise ValueError(f'the batch has no rows {absent} to replace')
            if gaps := [k for k in keys if incomplete[k]]:
                raise ValueError(_incomplete(made.row_source, given.loc[gaps], batch))
            batch.set_table(_with_cells(table, given.loc[keys]))
        else:
            if held := [k for k in keys if k in table.index]:
                raise ValueError(f'rows {held} are in the batch already')
            batch.set_table(
                pd.concat([table, given.loc[keys].reindex(columns=table.columns)])
            )
        self._mark_seen(label, made, made.seen_keys | set(keys))

    def _mark_seen(
        self, label: str, made: SourceEntry, seen_keys: frozenset[str]
    ) -> None:
        """Store ``seen_keys`` as those of the source of ``label``, if changed."""
        if seen_keys != made.seen_keys:
            kept = replace(made, seen_keys=seen_keys)
            SOURCE.save(self.manager.definitions, label, kept)


def _upstream_first(upstream: Mapping[str, str | None]) -> tuple[str, ...]:
    """
    The keys of ``upstream`` in their order, except that a key comes after the
    key it maps to. Raises ``ValueError`` if keys map to each other in a cycle.
    """
    ordered: dict[str, None] = {}

    def visit(label: str, path: tuple[str, ...]) -> None:
        if label in path:
            cycle = ' -> '.join((*path[path.index(label) :], label))
            raise ValueError(f'the batches read each other in a cycle: {cycle}')
        if label not in ordered:
            if (read := upstream[label]) in upstream:
                visit(read, (*path, label))
            ordered[label] = None

    for label in upstream:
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
    now = data_of(typed(given.loc[keys, columns], batch.spec.params))['data']
    was = data_of(table.loc[keys, columns])['data']
    differ = {
        n[KEY]: ', '.join(c for c in columns if n[c] != w[c])
        for n, w in zip(now, was, strict=True)
    }
    return {k: names for k, names in differ.items() if names}


def _with_cells(table: pd.DataFrame, rows: pd.DataFrame) -> pd.DataFrame:
    """Set the cells of ``rows`` in ``table`` at the columns both have; ``table``."""
    for c in [c for c in table.columns if c in rows.columns]:
        cells = [rows.at[k, c] if k in rows.index else v for k, v in table[c].items()]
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
