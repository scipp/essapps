# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A batch run as a command: reduce its rows, wait, and return its batch table
with what came of each row::

    reduce_batch(batch)
    #        sample     name   status  record   failure       total
    # key
    # 60339  run:60339  water  done    3f2a...                0.5
    # 60340  run:60340  sds    failed  81c0...  refused: ...

A table file written from the result reads back as the batch table:
:func:`~.table.read_table` drops the columns of :data:`~.table.RESULT` and of
the plain outputs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

import pandas as pd

from ess.apps.client import Client
from ess.apps.records import Record, Status, Template
from ess.apps.texts import PlainValue, text
from ess.spec.refs import loc_text

from .reduction import Batch, record_name, stored_title
from .state import RowState, Which, to_reduce
from .table import RESULT, plain_outputs, plain_value
from .templates import checked_settings


def reduce_table(
    client: Client,
    template: Template,
    table: pd.DataFrame,
    *,
    label: str,
    staged: bool = False,
    persist: bool | Sequence[str] = False,
    remaining: bool = False,
    settings_changed: bool = False,
) -> pd.DataFrame:
    """
    Returns ``table`` with what came of each row, after reducing the rows
    with the settings of ``template`` and waiting.

    The spec is the one of the template's name that the workspace binds
    (:meth:`~ess.apps.Client.spec_named`). The batch has no definitions, so no
    manager lists it.

    Parameters
    ----------
    template:
        The settings, as :func:`~.templates.checked_settings` reads them.
    table:
        The batch table, as :meth:`~.reduction.Batch.set_table` accepts it.
    label:
        The label of the records. Give each batch its own: a batch is found
        again by its label.
    staged:
        Run the rows through a stage.
    persist:
        As in :meth:`~ess.apps.Client.submit`.
    remaining, settings_changed:
        As in :func:`reduce_batch`.

    Raises
    ------
    KeyError
        If the workspace binds no spec of the template's name.
    SubmitError, ValueError
        As :func:`~.templates.checked_settings`, :func:`reduce_batch` and
        :class:`~.reduction.Batch` raise them.
    """
    spec = client.spec_named(template.spec.name)
    batch = Batch(
        client,
        spec,
        label=label,
        settings=checked_settings(spec, template),
        table=table,
        staged=staged,
        persist=persist,
    )
    return reduce_batch(batch, remaining=remaining, settings_changed=settings_changed)


def reduce_batch(
    batch: Batch,
    keys: Sequence[str] | None = None,
    *,
    remaining: bool = False,
    settings_changed: bool = False,
) -> pd.DataFrame:
    """
    Returns the rows of ``keys``, or all rows, with what came of each
    (:func:`with_results`), after reducing them and waiting.

    ``batch`` is closed afterwards.

    Parameters
    ----------
    remaining:
        Reduce only the rows that :func:`~.state.left_to_reduce` returns. It
        leaves the rows with status ``settings changed``, and the rows that
        cannot run, with status ``incomplete``.
    settings_changed:
        With ``remaining``, also reduce the rows with status ``settings
        changed`` (:func:`~.state.with_changed_settings`).

    Raises
    ------
    SubmitError
        If the settings are invalid, or, without ``remaining``, a row cannot
        run. Nothing is submitted.
    ValueError
        If a parameter column has the name of a column of :data:`RESULT`.
    """
    if taken := sorted(set(batch.parameter_columns) & set(RESULT)):
        raise ValueError(f'a table cannot hold the blank {", ".join(taken)}')
    client = batch.client
    which: list[Which] = ['remaining'] if remaining else ['all']
    if remaining and settings_changed:
        which.append('settings changed')
    try:
        # Records that a workspace went on with after a restart finish first.
        found = batch.state(keys, compare=False).values()
        client.wait([s.record for s in found if s.record])
        states = batch.state(keys)
        left = {k for w in which for k in to_reduce(states, w)}
        # Without remaining, a row that cannot run is passed too, so that reduce
        # raises for it by key.
        picked = [
            k for k, s in states.items() if k in left or (s.problems and not remaining)
        ]
        client.wait(batch.reduce(picked))
    except KeyboardInterrupt:
        batch.cancel()
        raise
    finally:
        batch.close()
    return with_results(batch, batch.state(keys), keys)


def with_results(
    batch: Batch,
    states: Mapping[str, RowState],
    keys: Sequence[str] | None = None,
) -> pd.DataFrame:
    """
    The rows of ``keys`` of the batch table, or all rows, with the columns of
    :data:`RESULT` set from ``states``, then a column per plain output of the
    spec (:func:`~.table.plain_outputs`), except one named like a column of
    :data:`RESULT`. A cell of a ``ScalarVariable`` output holds its unit, as
    ``5000.0 mm``, and a float has all its digits. The column has the name
    of the output, which :func:`~.table.read_table` drops.

    ``status`` is :attr:`~.state.RowState.status`, ``record`` the ID of the
    row's result, ``failure`` why the row has status ``incomplete``
    (:attr:`~.state.RowState.problems`) or else why its result failed, and
    ``newer`` the records read whose rows have a newer result
    (:attr:`~.state.RowState.newer`), such as::

        failure     background: empty
        newer       background: row 70001 of iofq has a newer result 9f3a...

    Each is empty text where there is no value, as an output of a row without
    a completed record is.
    """
    client = batch.client
    kept = batch.definitions
    frame = batch.table()
    if keys is not None:
        frame = frame.loc[list(keys)]
    keys = list(frame.index)
    records = [states[key].record for key in keys]
    found = [r for r in records if r is not None]
    ids = ['' if r is None else r.id for r in records]
    failure = {
        r.id: why or '' for r, why in zip(found, client.failure(found), strict=True)
    }
    title = stored_title(kept)
    names = [n for n in plain_outputs(batch.spec) if n not in RESULT]
    states_of = [states[key] for key in keys]
    values = [
        output_values(client, s.record, names)
        if names and s.record is not None and s.record_status is Status.COMPLETED
        else {}
        for s in states_of
    ]
    return frame.drop(columns=[*RESULT, *names], errors='ignore').assign(
        status=[states[key].status for key in keys],
        record=ids,
        failure=[
            problems_text(s) if s.status == 'incomplete' else failure.get(i, '')
            for s, i in zip(states_of, ids, strict=True)
        ],
        newer=[newer_text(states[key], title) for key in keys],
        **{n: [text(v.get(n), digits=None) for v in values] for n in names},
    )


def output_values(
    client: Client, record: Record, names: Sequence[str]
) -> dict[str, PlainValue]:
    """
    The plain outputs ``names`` that the completed ``record`` returned, by
    name, each as :func:`~.table.plain_value`.
    """
    readable = client.readable([record])[0]
    return {n: plain_value(client.output(record, n)) for n in names if n in readable}


def problems_text(state: RowState) -> str:
    """Why the row of ``state`` cannot be reduced, without its key."""
    return '; '.join(str(replace(p, request_key=None)) for p in state.problems)


def newer_text(state: RowState, title: Callable[[str], str]) -> str:
    """
    The column ``newer`` of :func:`with_results` of a row, with the title of a
    batch by its label from ``title``.
    """
    return '; '.join(
        f'{loc_text(n.loc)}: {record_name(n.result, title)} has a newer result '
        f'{n.result.id}'
        for n in state.newer
    )
