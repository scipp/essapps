# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``runs`` reads the files table and makes the batch of the runs. The other
sources read that batch, so a role, a sample, a can or a sequence that a person
edits there reaches the rows that they make later. ``measured-runs`` keys a row
by the key of its run in the batch of the runs, ``combined`` by its sequence,
the run number of the first run of the sequence, and ``subtracted`` as the
batch of I(Q) that it reads.

``essbatch`` reads them from the application, ``-a ess.instruments.loki.app:LOKI``,
and one source by its name, such as ``essbatch -a ... rows runs``.
"""

import sys
from collections import Counter
from typing import Literal

import pandas as pd
from ess.batch import FilesTable, RowSource
from ess.batch.table import KEY
from pydantic import BaseModel, Field

from ess.spec import Referenced, RunFile, TransmissionRunFile

from .specs import COMBINED_IOFQ, IOFQ, IofQ

Role = Literal['sample', 'transmission', 'background', 'empty_beam']


class RunFills(BaseModel):
    run: RunFile


class RunNotes(BaseModel):
    name: str | None = None
    role: Role | None = None
    sample: str | None = Field(default=None, title='Sample name')
    can: str | None = Field(
        default=None,
        title='Can run',
        description='For a sample run: the run number of the can to subtract.',
    )
    sequence: str | None = Field(
        default=None,
        title='Sequence',
        description='The run number of the first run of a sequence of runs '
        'measured to be combined. A run without it is in the sequence of its own '
        'run number.',
    )


class RunsRead(BaseModel):
    run: RunFile
    role: Role | None
    sample: str | None


class MeasuredFills(BaseModel):
    run: RunFile
    transmission: TransmissionRunFile


Verdict = Literal['good', 'bad']


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']
    # Left out by pair_by_sample, so it is the person's.
    verdict: Verdict | None = Field(
        default=None,
        description='Whether the I(Q) of the run is good, to combine it with the '
        'other good runs of its sequence.',
    )


class SequenceRead(BaseModel):
    sequence: str | None


class JudgedRead(BaseModel):
    run: RunFile
    transmission: TransmissionRunFile
    name: str | None
    role: Role | None
    verdict: Verdict | None


class CombinedFills(BaseModel):
    run: list[RunFile]
    transmission: TransmissionRunFile


class CombinedNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background'] | None


class CansRead(BaseModel):
    can: str | None
    sequence: str | None


class IofQRead(BaseModel):
    iofq: Referenced[IofQ]
    name: str | None
    role: Role | None


class SubtractedFills(BaseModel):
    sample: Referenced[IofQ]
    background: Referenced[IofQ]


class SubtractedNotes(BaseModel):
    name: str | None
    can: str | None


def per_run(files: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per raw run, in the order measured, with the title of its
    file as ``name``, and its role, sample, can and sequence from its metadata.

    A row is keyed by its run, or by the file where two files have the same run,
    such as a run ingested twice::

        #               run    title  role    sample  can    sequence
        # file
        # pid:p/70004  70004  water  sample  water   70001  None
        # pid:p/70005  70005  water  sample  water   70001  70004

    makes::

        #        run          name   role    sample  can    sequence
        # key
        # 70004  pid:p/70004  water  sample  water   70001  <NA>
        # 70005  pid:p/70005  water  sample  water   70001  70004
    """
    files = files.loc[
        sorted(files.index, key=lambda f: (_measured(str(files.at[f, 'run'])), f))
    ]
    runs = Counter(files['run'].dropna().map(str))
    keys = [
        str(run) if runs[str(run)] == 1 else file for file, run in files['run'].items()
    ]
    rows = pd.DataFrame(
        {
            'run': files.index,
            'name': files['title'].map(_text),
            **{
                name: files[name].map(_text)
                for name in ('role', 'sample', 'can', 'sequence')
            },
        },
        index=files.index,
    )
    return rows.set_axis(pd.Index(keys, name=KEY))


def pair_by_sample(runs: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per run of role sample or background, with its role and the
    last transmission run of its sample, of ``runs``, the batch of the runs::

        #        run        role          sample
        # key
        # 70001  run:70001  sample        water
        # 70002  run:70002  transmission  water
        # 70003  run:70003  transmission  water

    makes::

        #        name   role    run        transmission
        # key
        # 70001  water  sample  run:70001  run:70003

    A can is a run of role ``background``, and its sample is the name of the can.
    """
    runs = runs.loc[sorted(runs.index, key=_measured)]
    role = runs['role'].fillna('')
    of_sample = runs[(role == 'transmission') & runs['sample'].notna()]
    # The last of each sample wins.
    transmission = dict(zip(of_sample['sample'], of_sample['run'], strict=True))
    measured = runs[role.isin(['sample', 'background'])]
    return pd.DataFrame(
        {
            'name': measured['sample'],
            'role': measured['role'],
            'run': measured['run'],
            'transmission': measured['sample'].map(transmission),
        },
        index=measured.index,
    )


def combined(runs: pd.DataFrame, iofq: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per sequence of runs of ``runs``, the batch of the runs, with
    the runs whose verdict is good in ``iofq``, a batch of I(Q), keyed by the
    sequence::

        # runs:            iofq:
        #        sequence         run        transmission  name   role    verdict
        # key              key
        # 70001  <NA>      70001  run:70001  run:70009     water  sample  bad
        # 70002  70001     70002  run:70002  run:70009     water  sample  good
        # 70003  70001     70003  run:70003  run:70009     water  sample  good
        # 70004  <NA>      70004  run:70004  run:70009     water  sample  <NA>

    makes::

        #        run                         transmission  name   role
        # key
        # 70001  ['run:70002', 'run:70003']  run:70009     water  sample

    A run without a row in ``runs`` is in the sequence of its own key. If the
    good runs of a sequence differ in ``transmission``, that cell is empty. If
    they differ in ``name`` or ``role``, ``run`` is empty, so that a sample is
    never combined with a can.
    """
    sequence = _sequences(runs)
    good = iofq[iofq['verdict'].fillna('') == 'good']
    good = good.loc[sorted(good.index, key=_measured)]
    of_run = good.index.map(lambda key: sequence.get(key, key))
    rows = {key: _combined(of_key) for key, of_key in good.groupby(of_run, sort=False)}
    keys = sorted(rows, key=_measured)
    return pd.DataFrame(
        [rows[key] for key in keys],
        index=pd.Index(keys, name=KEY, dtype=object),
        columns=['run', 'transmission', 'name', 'role'],
    )


def _combined(good: pd.DataFrame) -> dict[str, object]:
    """The row of the good runs of one sequence, as :func:`combined` states."""
    agreed = {
        name: good[name].nunique(dropna=False) == 1
        for name in ('transmission', 'name', 'role')
    }
    first = good.iloc[0]
    return {
        'run': list(good['run']) if agreed['name'] and agreed['role'] else None,
        **{name: first[name] if same else None for name, same in agreed.items()},
    }


def subtracted(runs: pd.DataFrame, iofq: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per row of role sample of ``iofq``, a batch of I(Q) or of
    combined I(Q), whose I(Q) is done, with that I(Q) and the I(Q) of its can.
    ``runs`` is the batch of the runs. The column ``can`` refers to the can by
    its run number::

        # runs:                   iofq:
        #        can    sequence         iofq     name   role
        # key                     key
        # 70001  <NA>   <NA>      70001  r1.iofq  can    background
        # 70004  <NA>   <NA>      70004  r4.iofq  water  sample
        # 70005  70001  70004

    makes::

        #        name   can    sample   background
        # key
        # 70004  water  70001  r4.iofq  r1.iofq

    The can of a row is the can of its own run, else the one can that the
    runs of its sequence state. The I(Q) of a can is that of the can's row in
    ``iofq``, else that of the row of the can's sequence. ``background`` is
    empty while that row is not done, and if no can is found.
    """
    sequence = _sequences(runs)
    cans = runs['can'].dropna()
    done = iofq['iofq'].notna()
    samples = iofq[(iofq['role'].fillna('') == 'sample') & done]
    can = pd.Series(
        [_can(key, cans, sequence) for key in samples.index],
        index=samples.index,
        dtype=object,
    )
    return pd.DataFrame(
        {
            'name': samples['name'],
            'can': can,
            'sample': samples['iofq'],
            'background': can.map(lambda c: _iofq_of(c, iofq['iofq'], sequence)),
        },
        index=samples.index,
    )


def _sequences(runs: pd.DataFrame) -> pd.Series:
    """The sequence of each row of ``runs``, the batch of the runs: its key if none."""
    return runs['sequence'].fillna(runs.index.to_series())


def _can(key: str, cans: pd.Series, sequence: pd.Series) -> str | None:
    """The can of the row ``key``: that of its run, else the one of its sequence."""
    if (own := cans.get(key)) is not None:
        return own
    of_sequence = set(cans[sequence[cans.index] == sequence.get(key, key)])
    return of_sequence.pop() if len(of_sequence) == 1 else None


def _iofq_of(can: str | None, iofq: pd.Series, sequence: pd.Series) -> str | None:
    """
    The I(Q) of ``can``: of its row, else of the row of its sequence. A row
    that is not done gives none, so a failed can is not replaced by another run.
    """
    if can is None:
        return None
    found = iofq.get(can if can in iofq.index else sequence.get(can, can))
    return None if found is None or pd.isna(found) else found


def _text(value: object) -> str | None:
    """``value`` as text, ``None`` if it is empty."""
    return None if value is None or pd.isna(value) or value == '' else str(value)


def run_range(table: pd.DataFrame) -> str:
    """
    Returns the first and the last run of ``table``, a batch table keyed by run
    number, such as ``'runs 60301\N{EN DASH}60327'``. A key that is no run
    number, such as a file where two files have the same run, is left out.
    """
    return _key_range(table, 'run')


def sequence_range(table: pd.DataFrame) -> str:
    """
    Returns the first and the last sequence of ``table``, a batch table keyed by
    sequence, such as ``'sequences 60301\N{EN DASH}60327'``, as :func:`run_range`.
    """
    return _key_range(table, 'sequence')


def _key_range(table: pd.DataFrame, noun: str) -> str:
    runs = sorted(int(key) for key in table.index if key.isdigit())
    if not runs:
        return f'no {noun}s'
    if len(runs) == 1:
        return f'{noun} {runs[0]}'
    return f'{noun}s {runs[0]}\N{EN DASH}{runs[-1]}'


def _measured(key: str) -> tuple[int, str]:
    """Orders keys by run number, keys that are no run number last."""
    return (int(key), '') if key.isdigit() else (sys.maxsize, key)


RUNS = RowSource(
    per_run,
    fills=RunFills,
    notes=RunNotes,
    reads={
        'files': FilesTable(
            metadata=('run', 'title', 'role', 'sample', 'can', 'sequence')
        )
    },
    description='The batch of the runs: a row per raw run, in the order '
    'measured, keyed by its run number, or by its file if two files have the '
    'same run. name is the title of the file. role, sample, can and sequence '
    'are taken from the metadata of the file when the row is added; a person '
    'edits them in the batch. sequence is the run number of the first run of '
    'the runs measured to be combined.',
)
"""A row per raw run, made by :func:`per_run`."""
MEASURED_RUNS = RowSource(
    pair_by_sample,
    fills=MeasuredFills,
    notes=MeasuredNotes,
    reads={'runs': RunsRead},
    description='For a batch of I(Q): a row per run of role sample or '
    'background in the batch of the runs, keyed as its row there, with its '
    'role. Its transmission is the run of role transmission with the same '
    'sample in the batch of the runs; of several, the one with the highest run '
    'number, whether measured before or after the run. A run without a sample '
    'name has no transmission run. verdict is empty, for a person to judge the '
    'I(Q) of each run good or bad.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
COMBINED = RowSource(
    combined,
    fills=CombinedFills,
    notes=CombinedNotes,
    reads={'runs': SequenceRead, 'iofq': JudgedRead},
    description='For a batch of loki-iofq-combined: a row per sequence of runs '
    'in the batch of the runs, keyed by its sequence, with the runs of the '
    'sequence whose verdict is good in a batch of I(Q), such as one of '
    'measured-runs, in the order measured. A sequence without a good run has '
    'no row. The row is incomplete if the good runs have different '
    'transmission runs, or different roles or sample names. A run without a '
    'sequence, or without a row in the batch of the runs, is in the sequence '
    'of its own run number. A changed verdict changes no row; replace the row '
    'to take it.',
)
"""A row per sequence of good runs, made by :func:`combined`."""
SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    reads={'runs': CansRead, 'iofq': IofQRead},
    description='For a batch of loki-subtract: a row per row of role sample '
    'whose I(Q) is done in a batch of loki-iofq or loki-iofq-combined, such as '
    'one of measured-runs or combined, keyed as there. sample is that I(Q). '
    'The can is the run number in the column can of the batch of the runs: of '
    'the run of the row, else the one can that the runs of its sequence state. '
    'background is the I(Q) of the row of the can in the batch of I(Q), else '
    'of the row of the sequence of the can. Until that row is done the row is '
    'incomplete, and so is a sample without a can.',
)
"""A row per sample done in a batch of I(Q), made by :func:`subtracted`."""
SOURCES = {
    'runs': RUNS,
    'measured-runs': MEASURED_RUNS,
    'combined': COMBINED,
    'subtracted': SUBTRACTED,
}
"""The sources of LoKI's batches, by name."""
STAGED = frozenset({IOFQ.name, COMBINED_IOFQ.name})
"""
The specs whose batches run through one stage, so that what does not depend on the
run, such as the monitors of the empty beam, is computed once.
"""
