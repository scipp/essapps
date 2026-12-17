# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""LoKI's row sources on plain data, and its batches on the coda file."""

from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from ess.batch import (
    Batch,
    BatchManager,
    FolderDefinitions,
    Intake,
    RowSource,
    files_table,
    frames,
    read_of,
    rows_of,
)
from ess.batch.export import export_source_name
from ess.batch.source import can_fill, can_read, outputs_read
from ess.batch.table import dtypes
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.batch import (
    COMBINED,
    MEASURED_RUNS,
    RUNS,
    SOURCES,
    SUBTRACTED,
    CansRead,
    IofQRead,
    JudgedRead,
    RunsRead,
    SequenceRead,
    combined,
    pair_by_sample,
    per_run,
    run_range,
    subtracted,
)
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.specs import (
    BANK_HISTOGRAM,
    COMBINED_IOFQ,
    IOFQ,
    RUN_SUMMARY,
    SUBTRACT,
    BeamCentre,
    IofQParams,
)

from ess.apps import Client, FolderFiles, Template, file, local
from ess.spec import FileRef

type Info = tuple[FileRef, dict[str, object]]


def info(run: int, **metadata: object) -> Info:
    return FileRef(file=f'uuid:{run}'), {'run': run, **metadata}


def runs_of(files: list[Info]) -> pd.DataFrame:
    """The rows that ``runs`` makes of ``files``: the batch of the runs."""
    (table,) = RUNS.reads.values()
    return per_run(files_table(dict(files), table.metadata))


def measured(files: list[Info]) -> pd.DataFrame:
    """The rows that ``measured-runs`` makes of the batch of the runs of ``files``."""
    return pair_by_sample(read_of(RunsRead, runs_of(files)))


def test_a_column_of_iofq_has_the_dtype_of_its_parameter() -> None:
    assert dtypes(IofQParams) == {
        'run': 'string',
        'transmission': 'string',
        'empty_beam': 'string',
        'direct_beam': 'string',
        'beam_centre': 'object',
        'wavelength': 'object',
        'wavelength_bands': 'Int64',
        'q': 'object',
        'corrections': 'object',
        'banks': 'object',
    }


def test_a_run_is_a_row_in_the_order_measured_keyed_by_its_run_number() -> None:
    rows = runs_of([info(70002), info(70001), info(9)])

    assert rows.index.tolist() == ['9', '70001', '70002']
    assert rows['run'].tolist() == ['uuid:9', 'uuid:70001', 'uuid:70002']


def test_a_run_of_two_files_is_a_row_per_file_keyed_by_the_file() -> None:
    files = [
        (FileRef(file=f'pid:p/{f}'), {'run': run})
        for f, run in zip('abc', '112', strict=True)
    ]

    assert runs_of(files).index.tolist() == ['pid:p/a', 'pid:p/b', '2']


def test_the_run_range_of_combined_runs_names_the_first_and_last_run() -> None:
    keys = ['60340', '60337+60339', '60341-60343+60345+pid:p/a', 'pid:p/b']
    table = pd.DataFrame(index=pd.Index(keys, name='key'))

    assert run_range(table) == 'runs 60337\N{EN DASH}60345'


def test_the_run_range_of_a_batch_leaves_out_the_rows_keyed_by_a_file() -> None:
    files = [
        (FileRef(file=f'pid:p/{f}'), {'run': run})
        for f, run in zip('abcd', '1123', strict=True)
    ]

    assert run_range(runs_of(files)) == 'runs 2\N{EN DASH}3'
    assert run_range(runs_of(files[:3])) == 'run 2'
    assert run_range(runs_of(files[:2])) == 'no runs'


def test_a_file_without_a_run_number_comes_last_keyed_by_the_file() -> None:
    rows = runs_of([(FileRef(file='uuid:x'), {}), info(2)])

    assert rows.index.tolist() == ['2', 'uuid:x']


def test_the_name_role_sample_and_can_of_a_run_are_taken_from_its_metadata() -> None:
    rows = runs_of(
        [
            info(1, title='water in can A', role='sample', sample='water', can=2),
            info(2, role='background', sample='can A', can=''),
        ]
    )

    assert rows.astype(object).where(rows.notna(), None).to_dict('index') == {
        '1': {
            'run': 'uuid:1',
            'name': 'water in can A',
            'role': 'sample',
            'sample': 'water',
            'can': '2',
            'sequence': None,
        },
        '2': {
            'run': 'uuid:2',
            'name': None,
            'role': 'background',
            'sample': 'can A',
            'can': None,
            'sequence': None,
        },
    }


def test_a_sample_run_pairs_with_the_last_transmission_run_of_its_sample() -> None:
    rows = measured(
        [
            info(1, role='sample', sample='water'),
            info(2, role='transmission', sample='water'),
            info(3, role='transmission', sample='water'),
            info(4, role='transmission', sample='sds'),
        ]
    )

    assert rows.to_dict('index') == {
        '1': {
            'name': 'water',
            'role': 'sample',
            'run': 'uuid:1',
            'transmission': 'uuid:3',
        }
    }


def test_measured_runs_are_samples_and_cans_with_their_role() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(2, role='transmission', sample='can'),
        info(3, role='sample', sample='water'),
        info(4, role='transmission', sample='water'),
        info(5, role='transmission'),
    ]

    assert measured(files).to_dict('index') == {
        '1': {
            'name': 'can',
            'role': 'background',
            'run': 'uuid:1',
            'transmission': 'uuid:2',
        },
        '3': {
            'name': 'water',
            'role': 'sample',
            'run': 'uuid:3',
            'transmission': 'uuid:4',
        },
    }


def test_the_last_transmission_run_does_not_depend_on_the_order_of_the_runs() -> None:
    runs = read_of(
        RunsRead,
        runs_of(
            [
                info(10, role='sample', sample='water'),
                info(9, role='transmission', sample='water'),
                info(11, role='transmission', sample='water'),
                info(2, role='sample', sample='water'),
            ]
        ),
    )

    rows = pair_by_sample(runs)

    pd.testing.assert_frame_equal(rows, pair_by_sample(runs.iloc[::-1]))
    assert rows['transmission'].to_dict() == {'2': 'uuid:11', '10': 'uuid:11'}


def test_a_measured_run_is_keyed_as_its_row_in_the_batch_of_the_runs() -> None:
    rows = measured(
        [
            info(342, role='sample', sample='water'),
            (FileRef(file='uuid:x'), {'role': 'sample', 'sample': 'oil'}),
        ]
    )

    assert list(rows.index) == ['342', 'uuid:x']


def test_a_sample_measured_twice_has_two_rows() -> None:
    rows = measured(
        [info(1, role='sample', sample='w'), info(2, role='sample', sample='w')]
    )

    assert list(rows.index) == ['1', '2']


@pytest.mark.parametrize(
    'files',
    [
        [info(1, role='sample')],
        [info(1, role='sample', sample='w')],
    ],
)
def test_a_sample_run_without_a_partner_has_an_empty_cell(
    files: list[Info],
) -> None:
    assert pd.isna(measured(files).at['1', 'transmission'])


def test_other_runs_make_no_row() -> None:
    assert measured([info(1, role='transmission'), info(2)]).empty


def judged(files: list[Info], verdicts: dict[str, str | None]) -> pd.DataFrame:
    """The rows that ``measured-runs`` makes of ``files``, with ``verdicts``."""
    return measured(files).assign(verdict=pd.Series(verdicts, dtype='string'))


def combine(runs: pd.DataFrame, iofq: pd.DataFrame) -> pd.DataFrame:
    """The rows that ``combined`` makes of ``runs`` and ``iofq``, two batch tables."""
    return combined(read_of(SequenceRead, runs), read_of(JudgedRead, iofq))


@pytest.fixture
def water() -> list[Info]:
    """
    Runs 1 to 5 of water, with the transmission run 9: 2 and 3 in the sequence
    of 1, 5 in the sequence of 4.
    """
    return [
        info(1, role='sample', sample='water'),
        info(2, role='sample', sample='water', sequence=1),
        info(3, role='sample', sample='water', sequence=1),
        info(4, role='sample', sample='water'),
        info(5, role='sample', sample='water', sequence=4),
        info(9, role='transmission', sample='water'),
    ]


def test_a_sequence_is_taken_from_the_metadata_as_text(water: list[Info]) -> None:
    assert runs_of(water)['sequence'].dropna().to_dict() == {
        '2': '1',
        '3': '1',
        '5': '4',
    }


def test_measured_runs_leave_the_verdict_to_the_person(water: list[Info]) -> None:
    assert 'verdict' in MEASURED_RUNS.notes.model_fields
    assert 'verdict' not in measured(water)


def test_combined_has_a_row_of_the_good_runs_of_each_sequence_keyed_by_its_runs(
    water: list[Info],
) -> None:
    iofq = judged(water, {'3': 'good', '1': 'good', '2': 'bad', '5': 'good'})

    rows = combine(runs_of(water), iofq.iloc[::-1])

    assert rows.to_dict('index') == {
        '1+3': {
            'run': ['uuid:1', 'uuid:3'],
            'transmission': 'uuid:9',
            'name': 'water',
            'role': 'sample',
            'selection': 'good',
            'sequence': '1',
        },
        '5': {
            'run': ['uuid:5'],
            'transmission': 'uuid:9',
            'name': 'water',
            'role': 'sample',
            'selection': 'good',
            'sequence': '4',
        },
    }


def test_doubtful_runs_give_a_second_row_with_the_good_runs(water: list[Info]) -> None:
    iofq = judged(water, {'1': 'good', '2': 'doubtful', '3': 'good', '4': 'doubtful'})

    rows = combine(runs_of(water), iofq)

    assert rows[['run', 'selection', 'sequence']].to_dict('index') == {
        '1+3': {'run': ['uuid:1', 'uuid:3'], 'selection': 'good', 'sequence': '1'},
        '1-3': {
            'run': ['uuid:1', 'uuid:2', 'uuid:3'],
            'selection': 'good + doubtful',
            'sequence': '1',
        },
        '4': {'run': ['uuid:4'], 'selection': 'good + doubtful', 'sequence': '4'},
    }


@pytest.mark.parametrize('verdict', ['bad', None])
def test_a_sequence_without_a_good_or_doubtful_run_has_no_row(
    water: list[Info], verdict: str | None
) -> None:
    iofq = judged(water, {'1': verdict, '2': verdict, '3': verdict, '4': 'good'})

    assert list(combine(runs_of(water), iofq).index) == ['4']


def test_the_key_shortens_consecutive_run_numbers_and_lists_files_as_they_are() -> None:
    numbers = [60337, 60338, 60339, 60341, 60343, 60344]
    files = [
        info(run, role='sample', sample='water', sequence=60337) for run in numbers
    ]
    files += [(FileRef(file=f'pid:p/{f}'), {'run': 60349}) for f in 'ab']
    runs = runs_of(files)
    runs.loc[['pid:p/a', 'pid:p/b'], ['role', 'sample', 'sequence']] = [
        'sample',
        'water',
        '60337',
    ]
    iofq = pair_by_sample(read_of(RunsRead, runs)).assign(verdict='good')

    (key,) = combine(runs, iofq).index

    assert key == '60337-60339+60341+60343-60344+pid:p/a+pid:p/b'


def test_the_key_of_many_runs_fits_a_folder_name_and_differs_by_the_runs() -> None:
    files = [
        info(run, role='sample', sample='water', sequence=60301)
        for run in range(60301, 60401)
    ]
    even = {str(run): 'good' for run in range(60302, 60401, 2)}
    runs = runs_of(files)

    rows = combine(runs, judged(files, even | {'60303': 'doubtful'}))
    other = combine(runs, judged(files, even | {'60305': 'doubtful'}))

    assert all(len(key) <= 60 for key in rows.index)
    assert rows.index[0].startswith('60302...60400 (50 runs, ')
    assert rows.index[1].startswith('60302...60400 (51 runs, ')
    assert rows.index[0] == other.index[0]
    assert rows.index[1] != other.index[1]
    assert run_range(rows) == 'runs 60302\N{EN DASH}60400'


def test_a_sequence_that_names_a_run_of_another_sequence_leaves_the_runs_empty(
    water: list[Info],
) -> None:
    runs = runs_of(water)
    runs.loc['3', 'sequence'] = '2'  # 3 -> 2 -> 1
    iofq = judged(water, {'1': 'good', '2': 'good', '3': 'good'})

    rows = combine(runs, iofq)

    assert rows.at['1-2', 'run'] == ['uuid:1', 'uuid:2']
    assert pd.isna(rows.at['3', 'run'])
    assert rows.at['3', 'sequence'] == '2'


def test_spaces_around_a_sequence_are_left_out(water: list[Info]) -> None:
    runs = runs_of(water)
    runs.loc['2', 'sequence'] = ' 1 '
    iofq = judged(water, {'1': 'good', '2': 'good'})

    rows = combine(runs, iofq)

    assert rows['sequence'].to_dict() == {'1-2': '1'}


def test_a_sequence_is_named_by_its_first_run_even_if_that_is_judged_bad(
    water: list[Info],
) -> None:
    iofq = judged(water, {'1': 'bad', '2': 'good', '3': 'good'})

    rows = combine(runs_of(water), iofq)

    assert rows['sequence'].to_dict() == {'2-3': '1'}


def test_a_run_without_a_row_in_the_batch_of_the_runs_is_a_sequence_of_its_own(
    water: list[Info],
) -> None:
    iofq = judged(water, {'1': 'good', '2': 'good'})

    rows = combine(runs_of(water).drop('2'), iofq)

    assert rows['sequence'].to_dict() == {'1': '1', '2': '2'}


def test_runs_with_different_transmission_runs_leave_it_empty(
    water: list[Info],
) -> None:
    iofq = judged(water, {'1': 'good', '2': 'doubtful'})
    iofq.loc['2', 'transmission'] = 'uuid:8'

    rows = combine(runs_of(water), iofq)

    assert rows.at['1', 'transmission'] == 'uuid:9'
    assert pd.isna(rows.at['1-2', 'transmission'])
    assert rows.at['1-2', 'run'] == ['uuid:1', 'uuid:2']


@pytest.mark.parametrize(
    ('column', 'value'), [('role', 'background'), ('name', 'oil'), ('name', None)]
)
def test_runs_of_different_roles_or_samples_leave_the_runs_empty(
    water: list[Info], column: str, value: str | None
) -> None:
    iofq = judged(water, {'1': 'good', '2': 'doubtful'})
    iofq.loc['2', column] = value

    rows = combine(runs_of(water), iofq)

    assert rows.at['1', 'run'] == ['uuid:1']
    assert pd.isna(rows.at['1-2', 'run'])
    assert pd.isna(rows.at['1-2', column])
    assert rows.at['1-2', 'transmission'] == 'uuid:9'


def iofq_read(table: pd.DataFrame, *done: str) -> pd.DataFrame:
    """What ``subtracted`` reads of ``table``, a batch table of I(Q), whose rows
    ``done`` have records ``r<key>``."""
    return read_of(
        IofQRead, table, outputs_read(IofQRead, IOFQ), {key: f'r{key}' for key in done}
    )


def cans(files: list[Info]) -> pd.DataFrame:
    """What ``subtracted`` reads of the batch of the runs of ``files``."""
    return read_of(CansRead, runs_of(files))


def test_subtracted_pairs_each_sample_done_with_the_iofq_of_its_can() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(4, role='sample', sample='water', can='1'),
        info(5, role='sample', sample='sds', can='1'),
        info(7, role='sample', sample='dmso', can='1'),
    ]

    rows = subtracted(cans(files), iofq_read(measured(files), '1', '4', '5'))

    assert rows.to_dict('index') == {
        '4': {
            'name': 'water',
            'can': '1',
            'sample': 'r4.iofq',
            'background': 'r1.iofq',
        },
        '5': {'name': 'sds', 'can': '1', 'sample': 'r5.iofq', 'background': 'r1.iofq'},
    }


@pytest.mark.parametrize(
    ('can', 'done'),
    [(None, ('1', '4')), ('1', ('4',)), ('2', ('1', '4'))],
    ids=['no can', 'can not done', 'can not in the batch read'],
)
def test_subtracted_leaves_the_background_empty_until_the_can_is_done(
    can: str | None, done: tuple[str, ...]
) -> None:
    sample = {} if can is None else {'can': can}
    files = [
        info(1, role='background', sample='can'),
        info(4, role='sample', sample='water', **sample),
    ]

    rows = subtracted(cans(files), iofq_read(measured(files), *done))

    assert rows.at['4', 'sample'] == 'r4.iofq'
    assert pd.isna(rows.at['4', 'background'])


def test_subtracted_takes_the_can_from_the_runs_and_the_role_from_the_iofq() -> None:
    files = [
        info(1, role='background', sample='a'),
        info(2, role='background', sample='b'),
        info(4, role='sample', sample='water', can='1'),
    ]
    iofq = iofq_read(measured(files), '1', '2', '4')
    runs = cans(files)
    runs.loc['4', 'can'] = '2'

    assert subtracted(runs, iofq).at['4', 'background'] == 'r2.iofq'
    iofq.loc['4', 'role'] = 'background'
    assert subtracted(runs, iofq).empty


@pytest.fixture
def sequences() -> list[Info]:
    """
    The can 1 and 2, in the sequence of 1, and the samples 4 and 5, in the
    sequence of 4. Only 5 states the can, as 2.
    """
    return [
        info(1, role='background', sample='can'),
        info(2, role='background', sample='can', sequence=1),
        info(4, role='sample', sample='water'),
        info(5, role='sample', sample='water', sequence=4, can=2),
    ]


def combined_iofq(*rows: tuple[str, str, str, str]) -> pd.DataFrame:
    """
    A batch table of combined I(Q) with a row per key, role, sequence and
    selection of ``rows``.
    """
    keys, roles, sequences, selections = zip(*rows, strict=True)
    return pd.DataFrame(
        {'name': None, 'role': roles, 'sequence': sequences, 'selection': selections},
        index=pd.Index(keys, name='key'),
    )


def test_subtracted_reads_the_can_of_a_sequence_and_the_good_row_of_the_can(
    sequences: list[Info],
) -> None:
    iofq = combined_iofq(
        ('1-2', 'background', '1', 'good'),
        ('1', 'background', '1', 'good + doubtful'),
        ('4-5', 'sample', '4', 'good'),
    )

    rows = subtracted(cans(sequences), iofq_read(iofq, '1-2', '1', '4-5'))

    assert rows.to_dict('index') == {
        '4-5': {
            'name': None,
            'can': '1-2',
            'sample': 'r4-5.iofq',
            'background': 'r1-2.iofq',
        }
    }


def test_a_can_in_the_sequence_of_the_sample_gives_neither_row_a_background(
    sequences: list[Info],
) -> None:
    runs = cans(sequences)
    runs.loc['5', 'can'] = '4'
    iofq = combined_iofq(
        ('4', 'sample', '4', 'good'), ('4-5', 'sample', '4', 'good + doubtful')
    )

    rows = subtracted(runs, iofq_read(iofq, '4', '4-5'))

    assert list(rows.index) == ['4', '4-5']
    assert rows['background'].isna().all()


def test_both_selections_of_a_sample_are_subtracted_from_one_background(
    sequences: list[Info],
) -> None:
    iofq = combined_iofq(
        ('1-2', 'background', '1', 'good'),
        ('4', 'sample', '4', 'good'),
        ('4-5', 'sample', '4', 'good + doubtful'),
    )

    rows = subtracted(cans(sequences), iofq_read(iofq, '1-2', '4', '4-5'))

    assert rows['background'].to_dict() == {'4': 'r1-2.iofq', '4-5': 'r1-2.iofq'}


@pytest.mark.parametrize(
    'can_rows',
    [
        [('1', 'background', '1', 'good'), ('1-2', 'background', '1', 'good')],
        [('1-2', 'background', '1', 'good + doubtful')],
    ],
    ids=['two good rows', 'no good row'],
)
def test_subtracted_leaves_the_background_empty_without_one_good_row_of_the_can(
    sequences: list[Info], can_rows: list[tuple[str, str, str, str]]
) -> None:
    iofq = combined_iofq(*can_rows, ('4-5', 'sample', '4', 'good'))

    rows = subtracted(cans(sequences), iofq_read(iofq, *iofq.index))

    assert rows.at['4-5', 'can'] == '2'
    assert pd.isna(rows.at['4-5', 'background'])


def test_subtracted_finds_no_can_if_the_runs_of_a_sequence_state_several() -> None:
    files = [
        info(1, role='background', sample='can'),
        info(2, role='background', sample='can'),
        info(4, role='sample', sample='water'),
        info(5, role='sample', sample='water', sequence=4, can=1),
        info(6, role='sample', sample='water', sequence=4, can=2),
    ]
    iofq = combined_iofq(
        ('1', 'background', '1', 'good'),
        ('2', 'background', '2', 'good'),
        ('4-6', 'sample', '4', 'good'),
    )

    rows = subtracted(cans(files), iofq_read(iofq, '1', '2', '4-6'))

    assert pd.isna(rows.at['4-6', 'can'])
    assert pd.isna(rows.at['4-6', 'background'])


def test_a_combined_row_takes_no_can_if_the_runs_of_its_sequence_state_several() -> (
    None
):
    files = [
        info(10, role='sample', sample='water', can=20),
        info(11, role='sample', sample='water', sequence=10, can=21),
        info(20, role='background', sample='can a'),
        info(21, role='background', sample='can b'),
    ]
    # Run 10 is judged bad, so the combined row holds run 11 only.
    iofq = combined_iofq(
        ('11', 'sample', '10', 'good'),
        ('20', 'background', '20', 'good'),
        ('21', 'background', '21', 'good'),
    )

    rows = subtracted(cans(files), iofq_read(iofq, '11', '20', '21'))

    assert pd.isna(rows.at['11', 'can'])
    assert pd.isna(rows.at['11', 'background'])


def test_a_run_of_a_batch_per_run_takes_the_one_can_of_its_sequence(
    sequences: list[Info],
) -> None:
    rows = subtracted(cans(sequences), iofq_read(measured(sequences), '1', '2', '4'))

    assert rows['can'].to_dict() == {'4': '2'}


def test_a_sample_is_never_its_own_background() -> None:
    # The can 12 was measured in the sequence of the sample and judged bad.
    files = [
        info(10, role='sample', sample='water', can=12),
        info(12, role='background', sample='can', sequence=10),
    ]
    iofq = combined_iofq(('10', 'sample', '10', 'good'))

    rows = subtracted(cans(files), iofq_read(iofq, '10'))

    assert rows.at['10', 'can'] == '12'
    assert pd.isna(rows.at['10', 'background'])


def test_a_sample_may_be_subtracted_from_another_sample() -> None:
    files = [
        info(1, role='sample', sample='solvent'),
        info(4, role='sample', sample='protein', can=1),
    ]

    rows = subtracted(cans(files), iofq_read(measured(files), '1', '4'))

    assert rows.at['4', 'background'] == 'r1.iofq'


def test_a_can_with_a_row_in_a_batch_per_run_is_not_replaced_by_its_sequence(
    sequences: list[Info],
) -> None:
    # The row of run 2 failed, and run 1 of its sequence is done.
    iofq = iofq_read(measured(sequences), '1', '5')

    rows = subtracted(cans(sequences), iofq)

    assert rows.at['5', 'can'] == '2'
    assert pd.isna(rows.at['5', 'background'])


def test_an_export_of_subtracted_is_described_by_the_runs_of_sample_and_can() -> None:
    source = LOKI.export_sources[export_source_name(SUBTRACT.name)]
    results = pd.DataFrame(
        {'result': ['r4.subtracted'], 'name': [None], 'can': ['1']},
        index=pd.Index(['4'], name='key'),
    )

    rows = source.rows(results=results)

    assert rows.at['4', 'about'] == 'Sample 4, can subtracted 1'


def test_runs_fill_the_summary_and_the_bank_histogram() -> None:
    assert can_fill(RUNS, RUN_SUMMARY)
    assert can_fill(RUNS, BANK_HISTOGRAM)


def test_measured_runs_fill_iofq_whose_iofq_subtracted_reads_to_fill_subtract() -> None:
    assert can_fill(MEASURED_RUNS, IOFQ)
    assert can_fill(SUBTRACTED, SUBTRACT)
    assert outputs_read(IofQRead, IOFQ) == {'iofq': 'iofq'}
    assert not can_read(IofQRead, SUBTRACT, ())


def test_combined_fills_combined_iofq_whose_iofq_subtracted_reads() -> None:
    assert can_fill(COMBINED, COMBINED_IOFQ)
    assert outputs_read(IofQRead, COMBINED_IOFQ) == {'iofq': 'iofq'}


@pytest.mark.parametrize('source', [MEASURED_RUNS, COMBINED])
def test_subtracted_and_combined_read_the_columns_of_a_batch_of_iofq(
    source: RowSource,
) -> None:
    columns = {*source.fills.model_fields, *source.notes.model_fields}

    assert can_read(IofQRead, COMBINED_IOFQ, columns)
    assert can_read(IofQRead, IOFQ, columns)
    if source is MEASURED_RUNS:
        assert can_read(JudgedRead, IOFQ, columns)


def test_the_batch_of_the_runs_has_the_columns_that_the_other_sources_read() -> None:
    columns = set(RUNS.fills.model_fields) | set(RUNS.notes.model_fields)

    for read in (RunsRead, CansRead, SequenceRead):
        assert can_read(read, RUN_SUMMARY, columns)


def test_the_source_gives_its_columns_without_files(tmp_path: Path) -> None:
    with local(proposal='p1', files=FolderFiles(tmp_path, []), bind=BINDINGS) as client:
        runs = read_of(RunsRead, rows_of(client, RUNS))
        table = rows_of(client, MEASURED_RUNS, {'runs': runs})
        batch = Batch(client, IOFQ, label='iofq', table=table)

    assert batch.parameter_columns == ('run', 'transmission')


def test_a_role_edited_in_the_batch_of_the_runs_reaches_the_rows_made_later(
    tmp_path: Path,
) -> None:
    (tmp_path / 'raw').mkdir()
    listed = [
        {'file': f'raw/{r}.nxs', 'run': r, 'kind': 'raw', 'sample': 'water'}
        | ({'role': role} if role else {})
        for r, role in ((1, 'sample'), (2, 'transmission'), (3, None))
    ]
    for row in listed:
        (tmp_path / row['file']).touch()
    files = FolderFiles(tmp_path, listed)
    with local(proposal='p1', files=files, bind=BINDINGS) as client:
        intake = Intake(
            BatchManager(client, definitions=FolderDefinitions(tmp_path)),
            sources=SOURCES,
        )
        runs = intake.create(RUN_SUMMARY.name, title='Runs', source='runs')
        upstream = {'runs': runs.label}
        before = intake.rows_of('measured-runs', upstream)
        table = runs.table()
        table.loc['3', 'role'] = 'sample'
        runs.set_table(table)
        after = intake.rows_of('measured-runs', upstream)

    assert before.index.tolist() == ['1']
    assert after['role'].to_dict() == {'1': 'sample', '3': 'sample'}
    assert after.at['3', 'transmission'] == table.at['2', 'run']


@pytest.fixture(scope='module')
def oil_file(coda_file: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The coda file as run 4, with only the events of its first four pulses."""
    path = tmp_path_factory.mktemp('oil') / 'oil.hdf'
    copy_run(coda_file, path, pulses=4, run='4')
    return path


@pytest.fixture
def client(
    coda_file: Path,
    can_file: Path,
    beam_file: Path,
    oil_file: Path,
    direct_beam: Path,
) -> Iterator[Client]:
    """
    Two sample runs, 1 with the can 2 and 4 with the can 3, and no transmission
    run.
    """
    table = [
        {'file': str(coda_file), 'run': 1, 'role': 'sample', 'sample': 'water'}
        | {'can': 2},
        {'file': str(can_file), 'run': 2, 'role': 'background', 'sample': 'can A'},
        {'file': str(beam_file), 'run': 3, 'role': 'background', 'sample': 'can B'},
        {'file': str(oil_file), 'run': 4, 'role': 'sample', 'sample': 'oil'}
        | {'can': 3},
        {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
    ]
    with local(
        proposal='p1', files=FolderFiles(coda_file.parent, table), bind=BINDINGS
    ) as client:
        yield client


def test_a_batch_of_subtracted_reads_the_iofq_of_samples_and_cans_of_another(
    client: Client, direct_beam: Path, beam_centre: BeamCentre
) -> None:
    settings = {
        'empty_beam': file(run=1),
        'direct_beam': file(path=direct_beam),
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
        'beam_centre': beam_centre.model_dump(),
        'banks': ['loki_detector_0', 'loki_detector_1'],
    }
    runs = rows_of(client, RUNS)
    # Run 1 is the transmission run of each row: the role of a raw file only
    # narrows what pairs and what a form offers.
    iofq = frames.reduce_table(
        client,
        Template(IOFQ, params=settings),
        rows_of(client, MEASURED_RUNS, {'runs': read_of(RunsRead, runs)}).assign(
            transmission='run:1'
        ),
        label='iofq',
        staged=True,
    )
    done_iofq = iofq['record'][iofq['status'] == 'done'].to_dict()
    read = {
        'runs': read_of(CansRead, runs),
        'iofq': read_of(IofQRead, iofq, outputs_read(IofQRead, IOFQ), done_iofq),
    }
    table = rows_of(client, SUBTRACTED, read)

    done = frames.reduce_table(client, Template(SUBTRACT), table, label='subtracted')

    assert list(iofq['status']) == ['done'] * 4
    assert list(done['status']) == ['done'] * 2
    records = client.records(ids=list(done['record']))
    result = {
        key: client.output(record, 'iofq')
        for key, record in zip(done.index, records, strict=True)
    }
    assert result['1'].intensity.sizes == {'Q': 100}
    assert {key: q.background_run for key, q in result.items()} == {'1': '2', '4': '3'}
