# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
One step of Follow on a batch.

A step is :func:`add`, then :func:`reduce`. The caller holds ``seen_keys``
from one step to the next. :class:`~.intake.Intake` stores them in
``source.json`` between the two, so that a row added stays seen if
:func:`reduce` raises.

How a step works: ``packages/essbatch/docs/batch.md``, "Follow".
Decision: ``docs/developer/adr/0013-follow-adds-the-rows-not-considered.md``.
Cost: ``docs/developer/automatic-reduction.md``, "Why a step reads every run".
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

import pandas as pd

from ess.apps.errors import SubmitError
from ess.apps.records import Record

from .reduction import Batch
from .source import complete
from .state import not_reduced
from .table import fitted_rows, with_columns


def added(
    table: pd.DataFrame,
    given: pd.DataFrame,
    source_columns: Collection[str],
    seen_keys: Collection[str],
) -> tuple[pd.DataFrame, pd.Index]:
    """
    The rows of ``given`` to add to ``table``, with the columns of ``table``
    (:func:`~.table.fitted_rows`), and the keys of the rows that are incomplete.

    A row is added if its key is neither seen nor in ``table`` and it
    is complete: it has a value in each of ``source_columns``. A row with such a key
    that is not complete is incomplete.
    """
    is_new = ~given.index.isin(list(seen_keys)) & ~given.index.isin(table.index)
    is_ready = complete(given, source_columns)
    new = with_columns(fitted_rows(given[is_new & is_ready], table), table.dtypes)
    return new, given.index[is_new & ~is_ready]


@dataclass(frozen=True)
class Added:
    """
    What :func:`add` did.

    Parameters
    ----------
    keys:
        The keys of the rows added, in the order of the batch table.
    seen_keys:
        The keys seen now: those given, those of the rows added, and those
        of the source that the batch table has.
    incomplete:
        The keys of the new rows that are not complete yet.
    """

    keys: tuple[str, ...]
    seen_keys: frozenset[str]
    incomplete: tuple[str, ...]


@dataclass(frozen=True)
class Step:
    """
    What a step did.

    Parameters
    ----------
    added:
        :attr:`Added.keys`.
    seen_keys:
        :attr:`Added.seen_keys`.
    submit_errors:
        Why the submission rejected each row, by key: the rows submitted that
        a ``SubmitError`` names, or every row submitted if the reason names
        none. If the settings are rejected, every row without a result that is
        ready as given, also a row whose cell would be rejected, since no cell
        is resolved then.
    incomplete:
        :attr:`Added.incomplete`.
    records:
        The records of the rows reduced, by key.
    """

    added: tuple[str, ...]
    seen_keys: frozenset[str]
    submit_errors: Mapping[str, str]
    incomplete: tuple[str, ...]
    records: Mapping[str, Record]


def add(batch: Batch, given: pd.DataFrame, seen_keys: Collection[str]) -> Added:
    """
    Add the rows of ``given`` that are new and complete (:func:`added`) to
    ``batch``.

    Parameters
    ----------
    batch:
        The batch.
    given:
        The rows that the source makes now (:func:`~.source.rows_of`).
    seen_keys:
        The keys of the source that the batch has seen.

    Raises
    ------
    ValueError
        If ``given`` lacks a source column of the batch, or the batch rejects
        a row; nothing is added.
    """
    table = batch.table()
    new, incomplete = added(table, given, batch.source_columns, seen_keys)
    if len(new):
        batch.set_table(pd.concat([table, new]))
    seen = frozenset(seen_keys) | set(new.index) | (set(given.index) & set(table.index))
    return Added(tuple(new.index), seen, tuple(incomplete))


def reduce(batch: Batch, added: Added) -> Step:
    """
    Reduce the rows of :func:`~.state.not_reduced`; the step of ``added`` and
    this. A row whose request is rejected does not hold back the others:
    :attr:`Step.submit_errors` states why.

    ``batch`` should persist what it submits (``persist=True``), since
    nothing releases its records.
    """
    # Only the rows without a result are compared: a step reduces no other.
    candidates = not_reduced(batch.state(compare=False))
    records: Mapping[str, Record] = {}
    try:
        state = batch.state(candidates)
    except SubmitError as error:
        submit_errors = dict.fromkeys(candidates, str(error))
    else:
        records, submit_errors = _reduce(batch, not_reduced(state))
    return Step(added.keys, added.seen_keys, submit_errors, added.incomplete, records)


def step(batch: Batch, given: pd.DataFrame, seen_keys: Collection[str]) -> Step:
    """
    :func:`add`, then :func:`reduce`, for a batch whose ``seen_keys`` the
    caller holds in memory: pass :attr:`Step.seen_keys` to the next step.
    """
    return reduce(batch, add(batch, given, seen_keys))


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
