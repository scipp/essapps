# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The commands of ``essbatch`` that act on a batch, from rows to follow."""

import json
from pathlib import Path

import pytest
from ess.batch import (
    FolderDefinitions,
)
from ess.batch.cli import main
from ess.batch.table import read_text

from .conftest import (
    arrive,
    intake_on,
    later,
    write_rows,
)


@pytest.mark.parametrize(
    ('pick', 'keys'),
    [(['--first', '2'], ['2', '3']), (['--last', '2'], ['1', '2']), (['--later'], [])],
    ids=['first', 'last', 'later'],
)
def test_reduce_with_a_source_makes_a_batch_of_the_rows_picked(
    command: list[str],
    cli_template: Path,
    folder: Path,
    pick: list[str],
    keys: list[str],
) -> None:
    out = folder / 'done.csv'
    reduce = [str(cli_template), '--source', 'pairs', *pick, '-l', 'x', '-o', str(out)]

    assert main([*command, 'reduce', *reduce]) == 0

    assert list(read_text(out)['key']) == keys


@pytest.mark.parametrize(
    ('pick', 'said'),
    [
        (['--first', '9'], '9 is not a complete row'),
        (['--first', '3', '--last', '2'], 'the row 3 comes after the row 2'),
        (['--later', '--first', '2'], 'arrive later has no first or last'),
    ],
)
def test_rows_picked_that_the_source_refuses_leave_no_batch(
    command: list[str],
    cli_template: Path,
    folder: Path,
    pick: list[str],
    said: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reduce = [str(cli_template), '--source', 'pairs', *pick, '-l', 'x']

    assert main([*command, 'reduce', *reduce]) == 2

    assert said in capsys.readouterr().err
    assert FolderDefinitions(folder).labels() == []


def test_rows_picked_without_a_source_are_refused_on_the_command_line(
    command: list[str], cli_template: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main([*command, 'reduce', str(cli_template), '--later', '-l', 'x'])

    assert '--later pick rows of --source' in capsys.readouterr().err


def test_add_puts_available_rows_into_the_batch_and_reduces_nothing(
    command: list[str], folder: Path
) -> None:
    with intake_on(folder) as intake:
        label = later(intake)
    available, added = folder / 'available.csv', folder / 'added.csv'
    act = command

    assert main([*act, 'available', '-l', label, '-o', str(available)]) == 0
    assert main([*act, 'add', '-l', label, '1', '-o', str(added)]) == 0

    assert read_text(available)[['key', 'incomplete']].to_dict('records') == [
        {'key': '1', 'incomplete': 'False'}
    ]
    assert read_text(added)[['key', 'status']].to_dict('records') == [
        {'key': '1', 'status': 'ready'}
    ]
    with intake_on(folder) as intake:
        assert list(intake.manager.batch(label).table().index) == ['2', '3', '1']
        assert intake.manager.client.records(label=label) == []


def test_a_table_file_reduced_into_a_batch_of_a_source_leaves_no_row_changed(
    command: list[str], cli_template: Path, folder: Path
) -> None:
    table, changed = folder / 'table.csv', folder / 'changed.csv'
    made = [str(cli_template), '--source', 'pairs', '-l', 'x', '-o', str(table)]
    available = ['available', '-l', 'x', '--changed', '-o', str(changed)]
    assert main([*command, 'reduce', *made]) == 0

    assert main([*command, 'reduce', str(cli_template), str(table), '-l', 'x']) == 0
    assert main([*command, *available]) == 0
    assert main([*command, 'add', '-l', 'x', '1', '--replace']) == 0

    assert read_text(changed).empty


def test_remove_removes_the_batch_and_says_that_its_records_stay(
    command: list[str], reduced_once: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*command, 'remove', '-l', 'x']) == 0

    assert 'its 2 records stay in the folder under the label' in capsys.readouterr().err
    with intake_on(reduced_once) as intake:
        assert intake.manager.headers() == {}
        assert len(intake.manager.client.records(label='x')) == 2
    assert main([*command, 'remove', '-l', 'x']) == 2


def test_clear_clears_the_results_of_a_batch_and_reduce_computes_them_again(
    command: list[str], reduced_once: Path
) -> None:
    shown = reduced_once / 'shown.csv'

    assert main([*command, 'clear', '-l', 'x']) == 0

    assert main([*command, 'show', '-l', 'x', '-o', str(shown)]) == 0
    assert set(read_text(shown)['status']) == {'cleared'}
    assert main([*command, 'reduce', '-l', 'x', '--remaining', '-o', str(shown)]) == 0
    assert set(read_text(shown)['status']) == {'done'}


def test_clear_of_a_row_leaves_it_out_of_the_rows_reduced_that_batches_counts(
    command: list[str], reduced_once: Path
) -> None:
    out = reduced_once / 'batches.csv'

    assert main([*command, 'clear', '-l', 'x', 'row-0']) == 0

    assert main([*command, 'batches', '-o', str(out)]) == 0
    assert read_text(out).loc[0, 'reduced'] == '1'


def test_clear_of_a_key_that_is_no_row_says_so_and_clears_nothing(
    command: list[str], reduced_once: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*command, 'clear', '-l', 'x', 'row-0', 'nope']) == 2

    assert capsys.readouterr().err == 'the batch has no row nope\n'
    with intake_on(reduced_once) as intake:
        client = intake.manager.client
        assert client.cleared(client.records(label='x')) == [False, False]


def test_clear_all_clears_the_records_of_a_removed_batch(
    command: list[str], reduced_once: Path
) -> None:
    assert main([*command, 'remove', '-l', 'x']) == 0

    assert main([*command, 'clear', '--all']) == 0

    with intake_on(reduced_once) as intake:
        client = intake.manager.client
        assert client.cleared(client.records(label='x')) == [True, True]


def test_remove_with_clear_clears_the_results_of_the_batch(
    command: list[str], reduced_once: Path
) -> None:
    assert main([*command, 'remove', '-l', 'x', '--clear']) == 0

    with intake_on(reduced_once) as intake:
        client = intake.manager.client
        assert client.cleared(client.records(label='x')) == [True, True]


def test_stop_ends_follow_on_the_batch_given_or_on_all_and_says_which(
    command: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with intake_on(folder) as intake:
        later(intake, follow=True, label='a')
        later(intake, follow=True, label='b')
        later(intake, follow=True, label='c')

    assert main([*command, 'stop', '-l', 'a']) == 0
    assert main([*command, 'stop', '-l', 'a']) == 0
    assert main([*command, 'stop', '--all']) == 0
    assert main([*command, 'stop', '--all']) == 0

    err = capsys.readouterr().err.splitlines()
    assert err == [
        'a follows no more',
        'a did not follow',
        'b, c follow no more',
        'no batch followed',
    ]
    with intake_on(folder) as intake:
        assert intake.following == ()


def test_follow_without_a_label_steps_the_batches_that_follow_or_is_refused(
    from_3: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*from_3, 'follow', '--steps', '1']) == 2
    assert (
        'no batch follows: follow -l LABEL lets one follow' in capsys.readouterr().err
    )
    with intake_on(folder) as intake:
        intake.follow('x')
        later(intake, follow=True, label='y')
    arrive(folder, 5)

    assert main([*from_3, 'follow', '--steps', '1']) == 0

    said = capsys.readouterr()
    assert 'following x, y: a step every 5 s, 1 step' in said.err
    assert 'x: added 5 | reducing 5' in said.out
    assert 'y: added 5 | reducing 2 3 5' in said.out


def test_follow_adds_and_reduces_the_rows_that_arrived_and_goes_on_where_it_ended(
    from_3: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arrive(folder, 5)
    arrive(folder, 6)
    assert main([*from_3, 'follow', '-l', 'x', '--steps', '1']) == 0
    first = capsys.readouterr().out
    arrive(folder, 7)

    assert main([*from_3, 'follow', '-l', 'x', '--steps', '2', '--interval', '0']) == 0

    assert 'added 5 6 | reducing 5 6' in first
    assert 'added 7 | reducing 7' in capsys.readouterr().out
    with intake_on(folder) as intake:
        records = intake.manager.client.records(label='x')
        assert sorted(r.member for r in records) == ['3', '5', '6', '7']
        assert intake.following == ('x',)


def test_follow_writes_an_object_per_line_with_json(
    from_3: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arrive(folder, 5)

    assert main(['--json', *from_3, 'follow', '-l', 'x', '--steps', '1']) == 0

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line['label'] for line in lines] == ['x'] * len(lines)
    assert lines[0]['added'] == ['5']
    assert lines[0]['reducing'] == ['5']
    assert {k: v for line in lines for k, v in line['ended'].items()} == {'5': 'done'}
    assert set(lines[0]) == {
        'time',
        'label',
        'added',
        'reducing',
        'ended',
        'failure',
        'submit_errors',
        'incomplete',
        'error',
    }
    assert [line['error'] for line in lines] == [None] * len(lines)


def test_follow_exits_with_3_if_a_row_failed_and_says_why(
    from_3: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arrive(folder, 5, content=-1)

    assert main([*from_3, 'follow', '-l', 'x', '--steps', '1']) == 3

    said = capsys.readouterr()
    assert 'failed 5 (' in said.out
    assert '1 row of x not done: show -l x states why' in said.err


@pytest.mark.parametrize(
    ('label', 'said'),
    [('nothing', 'nothing: no batch has the label'), ('y', 'y was not made from')],
)
def test_follow_on_a_batch_that_cannot_follow_is_refused(
    command: list[str],
    cli_template: Path,
    folder: Path,
    label: str,
    said: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = write_rows(folder, ['1'])
    assert main([*command, 'reduce', str(cli_template), str(runs), '-l', 'y']) == 0

    assert main([*command, 'follow', '-l', label, '--steps', '1']) == 2

    assert said in capsys.readouterr().err
