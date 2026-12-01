# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
One step of Follow on a batch.

The caller holds ``seen_keys`` from one step to the next
(:class:`~.intake.Intake` in ``source.json``).

How a step works: ``packages/essbatch/docs/batch.md``, "Follow".
Decision: ``docs/developer/adr/0013-follow-adds-the-rows-not-considered.md``.
Cost: ``docs/developer/automatic-reduction.md``, "Why a step reads every file".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

import pandas as pd

from ess.apps.errors import SubmitError, error_text
from ess.apps.records import Record

from .reduction import Batch
from .source import complete
from .state import not_reduced


class SourceError(ValueError):
    """
    The source of a step cannot list its rows, or the batch rejects the rows
    that it made: a defect of the code of the application.
    """


def added(
    table: pd.DataFrame,
    given: pd.DataFrame,
    source_columns: Collection[str],
    seen_keys: Collection[str],
) -> tuple[pd.DataFrame, pd.Index]:
    """
    The rows of ``given`` to add to ``table``, with the columns of ``table``,
    and the keys of the rows that are incomplete.

    A row is added if its key is neither seen nor in ``table`` and it
    is complete: it has a value in each of ``source_columns``. A row with such a key
    that is not complete is incomplete.
    """
    is_new = ~given.index.isin(list(seen_keys)) & ~given.index.isin(table.index)
    is_ready = complete(given, source_columns)
    new = given[is_new & is_ready].reindex(columns=table.columns)
    return new, given.index[is_new & ~is_ready]


@dataclass(frozen=True)
class Step:
    """
    What a step did.

    Parameters
    ----------
    added:
        The keys of the rows that the step added, in the order of the batch
        table.
    seen_keys:
        The keys seen after the step: those given to it, those of the
        rows it added, and those of the source that the batch table has.
    submit_errors:
        Why the submission rejected each row, by key: the rows submitted that
        a ``SubmitError`` names, or every row submitted if the reason names
        none. If the settings are rejected, every row without a result that is
        ready as given, also a row whose cell would be rejected, since no cell
        is resolved then.
    incomplete:
        The keys of the new rows that are not complete yet.
    records:
        The records of the rows reduced, by key.
    """

    added: tuple[str, ...]
    seen_keys: frozenset[str]
    submit_errors: Mapping[str, str]
    incomplete: tuple[str, ...]
    records: Mapping[str, Record]


def step(
    batch: Batch, rows: Callable[[], pd.DataFrame], seen_keys: Collection[str]
) -> Step:
    """
    Add the rows of the source that are new and complete to ``batch``, then
    reduce the rows of :func:`~.state.not_reduced`. A row whose request is
    rejected does not hold back the others: :attr:`Step.submit_errors` states why.

    Parameters
    ----------
    batch:
        The batch. It should persist what it submits (``persist=True``),
        since nothing releases its records.
    rows:
        Lists the rows of the source now, such as
        ``lambda: rows_of(client, source)`` (:func:`~.source.rows_of`).
    seen_keys:
        The keys of the source that the batch has seen.

    Raises
    ------
    SourceError
        If ``rows`` raises ``ValueError``, or the batch rejects the rows it
        returned; nothing is added.
    """
    table = batch.table()
    try:
        given = rows()
        new, incomplete = added(table, given, batch.source_columns, seen_keys)
        if len(new):
            batch.set_table(pd.concat([table, new]))
    except ValueError as error:
        raise SourceError(error_text(error)) from error
    now = frozenset(seen_keys) | set(new.index) | (set(given.index) & set(table.index))
    # Only the rows without a result are compared: a step reduces no other.
    candidates = not_reduced(batch.state(compare=False))
    try:
        state = batch.state(candidates)
    except SubmitError as error:
        submit_errors = dict.fromkeys(candidates, str(error))
        return Step(tuple(new.index), now, submit_errors, tuple(incomplete), {})
    records, submit_errors = _reduce(batch, not_reduced(state))
    return Step(tuple(new.index), now, submit_errors, tuple(incomplete), records)


def _reduce(batch: Batch, keys: list[str]) -> tuple[dict[str, Record], dict[str, str]]:
    """
    Submit ``keys``, less those a rejection names, or none if a rejection names
    none; the records by key, and why each row was rejected.
    """
    refused: dict[str, str] = {}
    while keys:
        try:
            return batch.reduce(keys), refused
        except SubmitError as error:  # noqa: PERF203
            named = set(keys).intersection(e.request_key for e in error.errors)
            if not named:
                return {}, refused | dict.fromkeys(keys, str(error))
            for key in named:
                errors = [e for e in error.errors if e.request_key == key]
                refused[key] = str(SubmitError(errors))
            keys = [k for k in keys if k not in named]
    return {}, refused
