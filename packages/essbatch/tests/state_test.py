# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""What is ready, left to do, and shown, on plain values: no client."""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import pytest
from ess.batch import (
    RowState,
    left_to_reduce,
    not_reduced,
    ready,
    to_reduce,
    with_changed_settings,
)
from ess.batch.state import Cleared, Which, changed_names, results, row_states
from pydantic import BaseModel

from ess.apps import Record, Request, SpecId, Status
from ess.apps.errors import FieldError
from ess.spec import OutputRef

SPEC = SpecId(name='iofq', version=1)


class Model(BaseModel):
    shared: int = 0
    sample: str
    thickness: float = 1.0


COLUMNS = ('sample', 'thickness')
OVERRIDES: defaultdict[str, frozenset[str]] = defaultdict(lambda: frozenset(COLUMNS))
"""Each row gives every column itself, in its cell."""


def record(
    id_: str, member: str | None, *, spec: SpecId = SPEC, by: str = 'me'
) -> Record:
    return Record(
        id=id_,
        request=Request(spec),
        proposal='p1',
        submitter='me',
        created=datetime(2026, 1, 1, tzinfo=UTC),
        outputs=(),
        label='iofq',
        member=member,
    )


def row(**cells: Any) -> dict[str, Any]:
    """The cells of a row as a batch gives them: an empty thickness its default."""
    return {'thickness': 1.0, **cells}


def states(
    cells: dict[str, dict[str, Any]], *found: Record, **status: Status
) -> dict[str, RowState]:
    return row_states(
        cells, COLUMNS, {r.member: r for r in found}, status, overrides=OVERRIDES
    )


def test_a_row_with_an_empty_required_cell_is_not_ready() -> None:
    found = states({'a': row(sample='x'), 'b': row()})

    assert ready(found) == ['a']
    assert [(e.request_key, e.loc) for e in found['b'].problems] == [('b', ('sample',))]


def test_a_cell_reading_a_failed_record_is_a_problem() -> None:
    ref = OutputRef(record='c', output='centre')
    found = states({'a': row(sample=ref)}, c=Status.FAILED)

    assert ready(found) == []
    assert 'failed' in found['a'].problems[0].msg


def test_a_cell_reading_a_pending_record_is_ready() -> None:
    ref = OutputRef(record='c', output='centre')

    assert ready(states({'a': row(sample=ref)}, c=Status.PENDING)) == ['a']


@pytest.mark.parametrize(
    ('status', 'left'),
    [
        (Status.COMPLETED, False),
        (Status.PENDING, False),
        (Status.FAILED, True),
        (Status.CANCELLED, True),
    ],
)
def test_what_is_left_to_do_by_status(status: Status, left: bool) -> None:
    found = states({'a': row(sample='x')}, record('1', 'a'), **{'1': status})

    assert left_to_reduce(found) == (['a'] if left else [])


def test_a_row_whose_result_is_cleared_is_shown_so_and_left_to_do() -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        {'a': frozenset({'shared'})},  # a setting changed, which a clear outranks
        cleared={'1': Cleared('iofq')},
        overrides=OVERRIDES,
    )

    assert found['a'].status == 'cleared'
    assert left_to_reduce(found) == ['a']
    assert with_changed_settings(found) == []


def test_a_reference_may_read_a_completed_result_that_is_not_cleared() -> None:
    status = {
        'done': Status.COMPLETED,
        'incomplete': Status.COMPLETED,
        'cleared': Status.COMPLETED,
        'running': Status.PENDING,
        'failed': Status.FAILED,
    }
    cells = {key: row(sample='x') for key in [*status, 'ready']}
    cells['incomplete'] = row()

    found = row_states(
        cells,
        COLUMNS,
        {key: record(key, key) for key in status},
        status,
        cleared={'cleared': Cleared('iofq')},
        overrides=OVERRIDES,
    )

    assert {key: s.status for key, s in found.items() if s.result_readable} == {
        'done': 'done',
        'incomplete': 'incomplete',
    }


@pytest.mark.parametrize(
    ('cleared', 'problem'),
    [
        (
            Cleared('centres'),
            'its outputs are cleared; reduce the batch centres again, then set '
            'sample to the new result',
        ),
        (
            Cleared('centres', newer=True),
            'its outputs are cleared; the batch centres has a newer result, set '
            'sample to it',
        ),
        (Cleared(None), 'its outputs are cleared'),
    ],
)
def test_a_cell_reading_a_cleared_record_says_how_to_point_it_to_a_result(
    cleared: Cleared, problem: str
) -> None:
    ref = OutputRef(record='c', output='centre')
    found = row_states(
        {'a': row(sample=ref)},
        COLUMNS,
        {},
        {'c': Status.COMPLETED},
        cleared={'c': cleared},
        overrides=OVERRIDES,
    )

    assert ready(found) == []
    assert [str(e) for e in found['a'].problems] == [f'a: sample: {problem}']


@pytest.mark.parametrize(
    ('status', 'changed', 'shown'),
    [
        (Status.COMPLETED, frozenset(), 'done'),
        (Status.COMPLETED, frozenset({'thickness'}), 'incomplete'),
        (Status.COMPLETED, None, 'incomplete'),  # not compared
        (Status.FAILED, frozenset(), 'incomplete'),
        (Status.CANCELLED, frozenset(), 'incomplete'),
    ],
)
def test_a_cell_reading_a_cleared_record_is_a_problem_only_of_a_row_to_reduce(
    status: Status, changed: frozenset[str] | None, shown: str
) -> None:
    ref = OutputRef(record='c', output='centre')
    found = row_states(
        {'a': row(sample=ref)},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': status, 'c': Status.COMPLETED},
        None if changed is None else {'a': changed},
        cleared={'c': Cleared('centres')},
        overrides=OVERRIDES,
    )

    assert found['a'].status == shown


def test_a_row_whose_result_is_cleared_reports_a_cleared_cell() -> None:
    ref = OutputRef(record='c', output='centre')
    found = row_states(
        {'a': row(sample=ref)},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED, 'c': Status.COMPLETED},
        cleared={'1': Cleared('iofq'), 'c': Cleared('centres')},
        overrides=OVERRIDES,
    )

    assert found['a'].status == 'incomplete'


@pytest.mark.parametrize('status', [Status.FAILED, Status.CANCELLED])
def test_a_cleared_row_that_failed_or_was_cancelled_shows_its_status(
    status: Status,
) -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': status},
        cleared={'1': Cleared('iofq')},
        overrides=OVERRIDES,
    )

    assert found['a'].status == status.value
    assert left_to_reduce(found) == ['a']


def test_a_row_without_a_result_is_left_to_do() -> None:
    assert left_to_reduce(states({'a': row(sample='x')})) == ['a']


@pytest.mark.parametrize(
    'outdated', [{'changed': {'a': frozenset({'thickness'})}}, {'spec_changed': {'a'}}]
)
def test_an_outdated_row_is_left_to_do_and_shown_as_outdated(
    outdated: dict[str, Any],
) -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        **outdated,
        overrides=OVERRIDES,
    )

    assert left_to_reduce(found) == ['a']
    assert found['a'].status == 'outdated'


@pytest.mark.parametrize('status', [Status.FAILED, Status.CANCELLED])
@pytest.mark.parametrize(
    'outdated', [{'changed': {'a': frozenset({'thickness'})}}, {'spec_changed': {'a'}}]
)
def test_a_failed_or_cancelled_row_reads_so_when_its_request_changed(
    status: Status, outdated: dict[str, Any]
) -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': status},
        **outdated,
        overrides=OVERRIDES,
    )

    assert left_to_reduce(found) == ['a']
    assert found['a'].status == str(status)


@pytest.mark.parametrize(
    ('status', 'changed', 'other', 'settings_changed', 'left'),
    [
        (Status.COMPLETED, {'shared'}, {}, True, False),
        (Status.COMPLETED, {'shared', 'thickness'}, {}, False, True),
        (Status.COMPLETED, {'shared'}, {'spec_changed': {'a'}}, False, True),
        (Status.COMPLETED, set(), {}, False, False),
        (Status.FAILED, {'shared'}, {}, False, True),
        (Status.PENDING, {'shared'}, {}, False, False),
    ],
)
def test_a_result_that_differs_only_at_settings_is_not_left_to_reduce(
    status: Status,
    changed: set[str],
    other: dict[str, Any],
    settings_changed: bool,
    left: bool,
) -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': status},
        changed={'a': frozenset(changed)},
        **other,
        overrides=OVERRIDES,
    )

    assert found['a'].settings_changed is settings_changed
    assert with_changed_settings(found) == (['a'] if settings_changed else [])
    assert left_to_reduce(found) == (['a'] if left else [])


def test_a_change_at_a_column_where_the_cell_is_empty_reads_settings_changed() -> None:
    found = row_states(
        {'a': row(sample='x'), 'b': row(sample='y')},
        COLUMNS,
        {'a': record('1', 'a'), 'b': record('2', 'b')},
        {'1': Status.COMPLETED, '2': Status.COMPLETED},
        changed={'a': frozenset({'thickness'}), 'b': frozenset({'thickness'})},
        overrides={'a': {'sample'}, 'b': {'sample', 'thickness'}},
    )

    assert {k: s.status for k, s in found.items()} == {
        'a': 'settings changed',
        'b': 'outdated',
    }


def test_a_row_that_cannot_run_does_not_read_settings_changed() -> None:
    found = row_states(
        {'a': row()},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        changed={'a': frozenset({'shared'})},
        overrides=OVERRIDES,
    )

    assert found['a'].problems
    assert with_changed_settings(found) == []


def settings_changed_and_new() -> dict[str, RowState]:
    """Row ``a`` reduced with earlier settings, ``b`` without a result."""
    return row_states(
        {'a': row(sample='x'), 'b': row(sample='y')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        changed={'a': frozenset({'shared'}), 'b': frozenset()},
        overrides=OVERRIDES,
    )


def test_a_row_reduced_with_earlier_settings_reads_settings_changed() -> None:
    found = settings_changed_and_new()

    assert {k: s.status for k, s in found.items()} == {
        'a': 'settings changed',
        'b': 'ready',
    }


@pytest.mark.parametrize(
    ('status', 'text'),
    [
        (None, 'ready'),
        (Status.PENDING, 'running'),
        (Status.COMPLETED, 'done'),
        (Status.FAILED, 'failed'),
        (Status.CANCELLED, 'cancelled'),
    ],
)
def test_a_row_reads_its_status_in_the_words_of_the_page(
    status: Status | None, text: str
) -> None:
    found = states(
        {'a': row(sample='x'), 'b': row()},
        *([] if status is None else [record('1', 'a')]),
        **({} if status is None else {'1': status}),
    )

    assert found['a'].status == text
    assert found['b'].status == 'incomplete'


@pytest.mark.parametrize(
    ('which', 'keys'),
    [('remaining', ['b']), ('settings changed', ['a']), ('all', ['a', 'b'])],
)
def test_the_rows_to_reduce_of_each_choice(which: Which, keys: list[str]) -> None:
    assert to_reduce(settings_changed_and_new(), which) == keys


def test_a_row_without_a_result_is_left_to_reduce() -> None:
    found = states({'a': row(sample='x'), 'b': row()})

    assert left_to_reduce(found) == ['a']


@pytest.mark.parametrize(
    ('status', 'other'),
    [
        (Status.COMPLETED, {}),
        (Status.COMPLETED, {'changed': {'a': frozenset({'sample'})}}),
        (Status.COMPLETED, {'spec_changed': {'a'}}),
        (Status.COMPLETED, {'changed': None}),
        (Status.FAILED, {}),
        (Status.CANCELLED, {}),
        (Status.PENDING, {}),
    ],
)
def test_a_row_with_a_result_is_not_reduced_by_a_step(
    status: Status, other: dict[str, Any]
) -> None:
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': status},
        **other,
        overrides=OVERRIDES,
    )

    assert not_reduced(found) == []


@pytest.mark.parametrize('changed', [{}, None])
def test_a_ready_row_without_a_result_is_reduced_by_a_step(
    changed: dict[str, frozenset[str]] | None,
) -> None:
    found = row_states(
        {'a': row(sample='x'), 'b': row()},
        COLUMNS,
        {},
        {},
        changed=changed,
        overrides=OVERRIDES,
    )

    assert not_reduced(found) == ['a']


def test_a_refused_value_is_a_problem_of_its_row() -> None:
    reason = FieldError('a', ('thickness',), 'must be positive')
    found = row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        refused={'a': (reason,)},
        overrides=OVERRIDES,
    )

    assert found['a'].problems == (reason,)
    assert left_to_reduce(found) == []


def test_the_result_of_a_row_is_its_newest_record_of_any_spec() -> None:
    older = SpecId(name='iofq', version=0)

    found = results([record('1', 'a'), record('2', 'a', spec=older), record('3', 'b')])

    assert {k: r.id for k, r in found.items()} == {'a': '2', 'b': '3'}


def test_a_value_differs_if_either_side_lacks_it() -> None:
    was = {'sample': 'x', 'thickness': 1.0, 'shared': 0}

    assert changed_names(
        {'sample': 'x', 'thickness': 1.0}, was, Model.model_fields
    ) == ['shared']
    assert changed_names({'sample': 'y', 'shared': 0}, was, ['sample', 'shared']) == [
        'sample'
    ]


def test_a_list_in_another_order_differs() -> None:
    assert changed_names({'runs': ['b', 'a']}, {'runs': ['a', 'b']}, ['runs']) == [
        'runs'
    ]


def not_compared() -> dict[str, RowState]:
    return row_states(
        {'a': row(sample='x')},
        COLUMNS,
        {'a': record('1', 'a')},
        {'1': Status.COMPLETED},
        changed=None,
        overrides=OVERRIDES,
    )


def test_a_completed_row_not_compared_reads_outdated() -> None:
    assert not_compared()['a'].status == 'outdated'


def test_a_completed_row_not_compared_is_not_reduced_again_by_either_rule() -> None:
    found = not_compared()

    assert with_changed_settings(found) == []
    assert left_to_reduce(found) == []


# A batch that reduces a row once, as an export to the catalogue.


def ran_once(sample: str, changed: frozenset[str], **cells: Any) -> RowState:
    """
    The state of a row of a batch that runs once, whose result completed with
    the sample ``r1``, and whose cells are now ``sample`` and ``cells``.
    """
    ref = OutputRef(record='r1', output='iofq')
    result = Record(
        id='e1',
        request=Request(SPEC, params={'sample': ref, 'thickness': 1.0}),
        proposal='p1',
        submitter='me',
        created=datetime(2026, 1, 1, tzinfo=UTC),
        outputs=(),
        label='iofq',
        member='a',
    )
    now = OutputRef(record=sample, output='iofq')
    return row_states(
        {'a': row(sample=now, **cells)},
        COLUMNS,
        {'a': result},
        {'e1': Status.COMPLETED, 'r1': Status.COMPLETED, 'r2': Status.COMPLETED},
        changed={'a': changed},
        overrides={'a': frozenset(['sample', *cells])},
        once=True,
    )['a']


def test_a_row_that_ran_once_is_not_ready_left_or_with_changed_settings() -> None:
    found = {
        'done': ran_once('r1', frozenset()),
        'settings': ran_once('r1', frozenset({'thickness'})),
    }

    assert found['settings'].status == 'settings changed'
    assert all(s.final for s in found.values())
    assert ready(found) == []
    assert left_to_reduce(found) == []
    assert with_changed_settings(found) == []
    assert to_reduce(found, 'all') == []


def test_a_row_that_ran_once_stays_final_when_another_cell_changes() -> None:
    found = {'a': ran_once('r1', frozenset({'thickness'}), thickness=2.0)}

    assert found['a'].status == 'outdated'
    assert found['a'].final
    assert left_to_reduce(found) == []


def test_a_row_that_ran_once_and_now_refers_to_a_newer_result_is_not_final() -> None:
    found = {'a': ran_once('r2', frozenset({'sample'}))}

    assert not found['a'].final
    assert left_to_reduce(found) == ['a']
