# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``runs`` reads the files table and makes the batch of the runs. The other
sources read that batch, so a cell that a person edits there reaches the rows
that they make later. ``subtracted`` reads the role and the name of a row from
the batch of I(Q), so an edit of these in the batch of the runs reaches it once
the row of I(Q) is replaced. ``measured-runs`` keys a row by the key of its run
in the batch of the runs, ``combined`` by the runs that it combines, such as
``60337-60339+60341``, and ``subtracted`` as the batch of I(Q) that it reads.

``essbatch`` reads them from the application, ``-a ess.instruments.loki.app:LOKI``,
and one source by its name, such as ``essbatch -a ... rows runs``.
"""

import hashlib
import re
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


Verdict = Literal['good', 'doubtful', 'bad']
Selection = Literal['good', 'good + doubtful']


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']
    # Left out by pair_by_sample, so it is the person's.
    verdict: Verdict | None = Field(
        default=None,
        description='Whether to combine the I(Q) of the run with the other runs '
        'of its sequence. good: nothing is wrong with it. doubtful: usable, '
        'depending on how strict one is; it is combined in a second row. bad, or '
        'empty: never combined.',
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
    selection: Selection | None = Field(
        default=None, description='The verdicts that runs were combined with.'
    )
    sequence: str | None = Field(
        default=None,
        title='Sequence',
        description='The run number of the first run of the sequence of the runs.',
    )


class CansRead(BaseModel):
    can: str | None
    sequence: str | None


class IofQRead(BaseModel):
    iofq: Referenced[IofQ]
    name: str | None
    role: Role | None
    # Given by a batch of combined I(Q) only.
    sequence: str | None = None
    selection: Selection | None = None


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
    Returns, per sequence of the runs of ``iofq``, a batch of I(Q), a row of its
    good runs, and if it has doubtful runs, a row of its good and doubtful runs.
    ``runs`` is the batch of the runs, which states the sequences::

        # runs:            iofq:
        #        sequence         run        name   role    verdict
        # key              key
        # 70001  <NA>      70001  run:70001  water  sample  bad
        # 70002  70001     70002  run:70002  water  sample  good
        # 70003  70001     70003  run:70003  water  sample  doubtful
        # 70004  70001     70004  run:70004  water  sample  good

    makes::

        #              run                    selection        sequence
        # key
        # 70002+70004  [run:70002, run:70004]  good             70001
        # 70002-70004  [run:70002, ...]        good + doubtful  70001

    with ``transmission``, ``name`` and ``role`` as the runs state them. A row
    is keyed by its runs: the run numbers in order, consecutive ones shortened,
    then the keys that are no run number, such as a file. A long key states only
    the first and the last run and their number.
    So another choice of runs is another row. Runs judged bad, or not judged,
    are never combined, and a sequence without a good or doubtful run has no
    row. A run without a row in ``runs`` is in the sequence of its own key.

    ``run`` is empty, so that the row is incomplete, if the runs of the row
    differ in ``name`` or ``role``, so that a sample is never combined with a
    can, or if the sequence is a run that states another sequence.
    ``transmission`` is empty if the runs differ in it.
    """
    sequence = _sequences(runs)
    usable = iofq[iofq['verdict'].isin(['good', 'doubtful'])]
    usable = usable.loc[sorted(usable.index, key=_measured)]
    of_run = usable.index.map(lambda key: sequence.get(key, key))
    rows: dict[str, dict[str, object]] = {}
    for of, judged in usable.groupby(of_run, sort=False):
        chained = sequence.get(of, of) != of  # such as 3 -> 2 -> 1
        good = judged[judged['verdict'] == 'good']
        if not good.empty:
            rows[_named(good.index)] = _combined(good, 'good', of, chained)
        if len(good) < len(judged):
            rows[_named(judged.index)] = _combined(
                judged, 'good + doubtful', of, chained
            )
    return pd.DataFrame(
        list(rows.values()),
        index=pd.Index(list(rows), name=KEY, dtype=object),
        columns=['run', 'transmission', 'name', 'role', 'selection', 'sequence'],
    )


def _combined(
    judged: pd.DataFrame, selection: str, sequence: str, chained: bool
) -> dict[str, object]:
    """The row of the runs ``judged``, as :func:`combined` states."""
    agreed = {
        name: judged[name].nunique(dropna=False) == 1
        for name in ('transmission', 'name', 'role')
    }
    first = judged.iloc[0]
    one_sample = agreed['name'] and agreed['role'] and not chained
    return {
        'run': list(judged['run']) if one_sample else None,
        **{name: first[name] if same else None for name, same in agreed.items()},
        'selection': selection,
        'sequence': sequence,
    }


_LONGEST_KEY = 60
"""Room for ten runs of five digits without a range."""


def _named(keys: pd.Index) -> str:
    """
    ``keys``, in the order given, joined by ``+``, with consecutive run
    numbers shortened to a range: ``60337-60339+60341``. A key names a folder of
    an export, so a name longer than :data:`_LONGEST_KEY` is replaced by the first
    and the last key, the number of keys, and a hash of the name:
    ``60337...60535 (100 runs, 1f0c9a)``.
    """
    spans: list[list[str]] = []
    for key in keys:
        last = spans[-1][-1] if spans else ''
        if key.isdigit() and last.isdigit() and int(key) == int(last) + 1:
            spans[-1].append(key)
        else:
            spans.append([key])
    name = '+'.join(s[0] if len(s) == 1 else f'{s[0]}-{s[-1]}' for s in spans)
    if len(name) <= _LONGEST_KEY:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:6]
    return f'{keys[0]}...{keys[-1]} ({len(keys)} runs, {digest})'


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

    The runs of the sequence of a row state its can: the one run in their cells
    ``can``, none if they state several. The sequence of a row of combined I(Q)
    is its cell ``sequence``; that of a row of a batch per run is the run's
    sequence in ``runs``, its own key if none. The background is the I(Q) of the
    can's row in a batch per run, and of the one row of selection good of the
    can's sequence in a batch of combined I(Q). So both selections of a sample
    have the same background, and ``can`` is the key of that row. If there is no
    such row or several, if it is not done, or if the can is in the sequence of
    the sample, ``background`` is empty and ``can`` is the run stated.
    """
    sequence = _sequences(runs)
    can_of = _cans(runs['can'].dropna(), sequence)
    keys = iofq.index.to_series()
    of_row = iofq['sequence'].fillna(keys.map(lambda key: sequence.get(key, key)))
    samples = iofq[(iofq['role'].fillna('') == 'sample') & iofq['iofq'].notna()]
    rows = []
    for key in samples.index:
        stated = can_of.get(of_row[key])
        row = _row_of_can(stated, iofq, sequence)
        if row is None or of_row[row] == of_row[key]:
            rows.append((stated, None))
        else:
            rows.append((row, iofq.at[row, 'iofq']))
    found = pd.DataFrame(
        rows, index=samples.index, columns=['can', 'background'], dtype=object
    )
    return pd.DataFrame(
        {
            'name': samples['name'],
            'can': found['can'],
            'sample': samples['iofq'],
            'background': found['background'],
        },
        index=samples.index,
    )


def _sequences(runs: pd.DataFrame) -> pd.Series:
    """
    The sequence of each row of ``runs``, the batch of the runs, without spaces
    around it; its key if none.
    """
    stated = runs['sequence'].str.strip().replace('', pd.NA)
    return stated.fillna(runs.index.to_series())


def _cans(cans: pd.Series, sequence: pd.Series) -> dict[str, str | None]:
    """By sequence, the one can that its runs state; ``None`` if several."""
    by_sequence = cans.groupby(sequence[cans.index])
    return {key: c.iloc[0] if c.nunique() == 1 else None for key, c in by_sequence}


def _row_of_can(can: str | None, iofq: pd.DataFrame, sequence: pd.Series) -> str | None:
    """
    The key of the row of ``iofq`` with the I(Q) of ``can``: of the run ``can``
    in a batch per run, without ``selection``, or of the row of selection good
    of its sequence. ``None`` if not one row is found, or if it is not done.
    """
    if can is None:
        return None
    selection = iofq['selection'].fillna('')
    found = iofq[
        ((selection == '') & (iofq.index == can))
        | ((selection == 'good') & (iofq['sequence'] == sequence.get(can, can)))
    ]
    return found.index[0] if found['iofq'].notna().tolist() == [True] else None


def _text(value: object) -> str | None:
    """``value`` as text, ``None`` if it is empty."""
    return None if value is None or pd.isna(value) or value == '' else str(value)


def run_range(table: pd.DataFrame) -> str:
    """
    Returns the first and the last run of ``table``, a batch table keyed by run
    number or by the runs combined (:func:`combined`), such as
    ``'runs 60301\N{EN DASH}60327'``. A file in a key, where two files have the
    same run, is left out.
    """
    parts = [part for key in table.index for part in re.split(r'\+|\.\.\.| ', key)]
    spans = [part.split('-') for part in parts if re.fullmatch(r'\d+(-\d+)?', part)]
    runs = sorted(int(run) for span in spans for run in span)
    if not runs:
        return 'no runs'
    if runs[0] == runs[-1]:
        return f'run {runs[0]}'
    return f'runs {runs[0]}\N{EN DASH}{runs[-1]}'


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
    'I(Q) of each run good, doubtful or bad.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
COMBINED = RowSource(
    combined,
    fills=CombinedFills,
    notes=CombinedNotes,
    reads={'runs': SequenceRead, 'iofq': JudgedRead},
    description='For a batch of loki-iofq-combined: per sequence of the runs in '
    'a batch of I(Q), such as one of measured-runs, a row of the runs judged '
    'good, and if some are doubtful, a row of the runs judged good or '
    'doubtful. A row is keyed by its runs, such as 60337-60339+60341, or by '
    'the first and the last if the key is long, such as 60337...60535 (100 '
    'runs, 1f0c9a). Its cell selection says which verdicts it took. '
    'The batch of the runs states the sequences. A run without a sequence, or '
    'without a row in the batch of the runs, is in the sequence of its own run '
    'number. The row is incomplete if its runs have different roles or sample '
    'names, or if its sequence is a run that states another sequence. '
    'transmission is empty if its runs have different transmission runs. '
    'After a verdict changes, Add rows offers the new choice of runs; the '
    'earlier rows keep their runs and results.',
)
"""Rows of the good, and of the good and doubtful runs of a sequence, made by
:func:`combined`."""
SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    reads={'runs': CansRead, 'iofq': IofQRead},
    description='For a batch of loki-subtract: a row per row of role sample '
    'whose I(Q) is done in a batch of loki-iofq or loki-iofq-combined, such as '
    'one of measured-runs or combined, keyed as there, with its name. sample '
    'is that I(Q). The runs of the sequence of the row state its can in the '
    'column can of the batch of the runs; a run without a sequence is one of '
    'its own. background is the I(Q) of the row of the can in a batch of I(Q) '
    'per run, and of the one row of selection good of the sequence of the can '
    'in a batch of combined I(Q); can is the key of that row. The row is '
    'incomplete if there is no such row or several, until it is done, if no '
    'can is stated or several are, and if the can is in the sequence of the '
    'sample.',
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
