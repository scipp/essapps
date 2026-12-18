# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``runs`` reads the files table and makes the batch of the runs. The other
sources read that batch, so a cell that a person edits there reaches the rows
that they make later. ``measured-runs`` and ``combined`` both make rows of
I(Q): ``measured-runs`` a row per run, keyed by the key of its run in the batch
of the runs, and ``combined`` a row of the good runs of each sequence, keyed by
the runs that it combines, such as ``60337-60339+60341``. ``subtracted`` reads
the role and the name of a row from a batch of I(Q), so an edit of these in the
batch of the runs reaches it once the row of I(Q) is replaced. It keys a row as
the batch of I(Q) that it reads.

``essbatch`` reads them from the application, ``-a ess.instruments.loki.app:LOKI``,
and one source by its name, such as ``essbatch -a ... rows runs``.
"""

import hashlib
import re
import sys
from collections import Counter
from typing import Literal

import pandas as pd
from ess.batch import FilesTable, Linked, RowSource
from ess.batch.table import KEY
from pydantic import BaseModel, Field

from ess.spec import Referenced, RunFile, TransmissionRunFile

from .specs import IOFQ, IofQ

Role = Literal['sample', 'transmission', 'background', 'empty_beam']
Verdict = Literal['good', 'undecided', 'bad']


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
    # Left out by per_run, so it is the person's.
    verdict: Verdict | None = Field(
        default=None,
        title='Verdict',
        description='On the I(Q) of a sample or can run. good: combined with the '
        'other good runs of its sequence. undecided: looked at, to be decided '
        'later; not combined. bad: not combined. Empty: not looked at yet; not '
        'combined.',
    )


VERDICT = {'verdict': Linked('runs', 'verdict', at='run')}
"""The verdict of the runs of a row of I(Q), shown from the batch of the runs."""


class RunsRead(BaseModel):
    run: RunFile
    role: Role | None
    sample: str | None


class JudgedRunsRead(RunsRead):
    sequence: str | None
    verdict: Verdict | None


class IofQFills(BaseModel):
    run: list[RunFile]
    transmission: TransmissionRunFile


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']


class CombinedNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background'] | None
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
    # Given by a batch of combined only.
    sequence: str | None = None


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
    last transmission run of its sample, of ``runs``, the batch of the runs.
    ``run`` is a list of that one run::

        #        run        role          sample
        # key
        # 70001  run:70001  sample        water
        # 70002  run:70002  transmission  water
        # 70003  run:70003  transmission  water

    makes::

        #        name   role    run          transmission
        # key
        # 70001  water  sample  [run:70001]  run:70003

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
            'run': measured['run'].map(lambda run: [run]),
            'transmission': measured['sample'].map(transmission),
        },
        index=measured.index,
    )


def combined(runs: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row of the good runs of each sequence of ``runs``, the batch of
    the runs::

        #        run        role    sample  sequence  verdict
        # key
        # 70001  run:70001  sample  water   <NA>      bad
        # 70002  run:70002  sample  water   70001     good
        # 70003  run:70003  sample  water   70001     undecided
        # 70004  run:70004  sample  water   70001     good

    makes::

        #              run                     sequence
        # key
        # 70002+70004  [run:70002, run:70004]  70001

    with ``transmission``, ``name`` and ``role`` as :func:`pair_by_sample` gives
    them. Only runs of role sample or background are combined. A row is keyed by
    its runs: the run numbers in order, consecutive ones shortened, then the keys
    that are no run number, such as a file. A long key states only the first and
    the last run and their number.
    So another choice of runs is another row. A sequence without a good run has
    no row.

    ``run`` is empty, so that the row is incomplete, if the runs of the row
    differ in ``name`` or ``role``, so that a sample is never combined with a
    can, or if the sequence is a run that states another sequence.
    ``transmission`` is that of the sample name, so it is empty if the runs
    differ in ``name``.
    """
    sequence = _sequences(runs)
    paired = pair_by_sample(runs)
    good = paired[runs.loc[paired.index, 'verdict'].fillna('') == 'good']
    rows: dict[str, dict[str, object]] = {}
    for of, together in good.groupby(sequence[good.index], sort=False):
        agreed = {
            name: together[name].nunique(dropna=False) == 1 for name in ('name', 'role')
        }
        first = together.iloc[0]
        chained = sequence.get(of, of) != of  # such as 3 -> 2 -> 1
        one_sample = agreed['name'] and agreed['role'] and not chained
        rows[_named(together.index)] = {
            'run': [run for one in together['run'] for run in one]
            if one_sample
            else None,
            # pair_by_sample finds the transmission run by the sample name.
            'transmission': first['transmission'] if agreed['name'] else None,
            **{name: first[name] if same else None for name, same in agreed.items()},
            'sequence': of,
        }
    return pd.DataFrame(
        list(rows.values()),
        index=pd.Index(list(rows), name=KEY, dtype=object),
        columns=['run', 'transmission', 'name', 'role', 'sequence'],
    )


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
    Returns a row per row of role sample of ``iofq``, a batch of I(Q), whose
    I(Q) is done, with that I(Q) and the I(Q) of its can.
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
    ``can``, none if they state several. The sequence of a row of a batch of
    :func:`combined` is its cell ``sequence``; that of a row of a batch per run,
    which states no sequence, is the run's sequence in ``runs``, its own key if
    none. The background is the I(Q) of the can's row in a batch per run, and of
    the one row of the can's sequence in a batch of :func:`combined`, and ``can``
    is the key of that row. If there is no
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
    in a batch per run, whose rows state no sequence, or of the row of its
    sequence. ``None`` if not one row is found, or if it is not done.
    """
    if can is None:
        return None
    stated = iofq['sequence'].fillna('')
    found = iofq[
        ((stated == '') & (iofq.index == can)) | (stated == sequence.get(can, can))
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
    'the runs measured to be combined. verdict is empty, for a person to judge '
    'the I(Q) of each sample or can run good, undecided or bad.',
)
"""A row per raw run, made by :func:`per_run`."""
MEASURED_RUNS = RowSource(
    pair_by_sample,
    fills=IofQFills,
    notes=MeasuredNotes,
    reads={'runs': RunsRead},
    shows=VERDICT,
    description='For a batch of loki-iofq: a row per run of role sample or '
    'background in the batch of the runs, keyed as its row there, with its '
    'role. Its transmission is the run of role transmission with the same '
    'sample in the batch of the runs; of several, the one with the highest run '
    'number, whether measured before or after the run. A run without a sample '
    'name has no transmission run. The page shows the verdict of the run from '
    'the batch of the runs, and sets it there.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
COMBINED = RowSource(
    combined,
    fills=IofQFills,
    notes=CombinedNotes,
    reads={'runs': JudgedRunsRead},
    shows=VERDICT,
    description='For a batch of loki-iofq: per sequence of the runs of role '
    'sample or background in the batch of the runs, a row of the runs whose '
    'verdict is good, with their transmission run as measured-runs pairs it. A '
    'row is keyed by its runs, such as 60337-60339+60341, or by the first and '
    'the last if the key is long, such as 60337...60535 (100 runs, 1f0c9a). A '
    'run without a sequence is in the sequence of its own run number. The row '
    'is incomplete if its runs have different roles or sample names, or if its '
    'sequence is a run that states another sequence. After a verdict changes, Add '
    'rows offers the new choice of runs; the earlier rows keep their runs and '
    'results. The page shows the verdicts of the runs of a row from the batch '
    'of the runs.',
)
"""A row of the good runs of a sequence, made by :func:`combined`."""
SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    reads={'runs': CansRead, 'iofq': IofQRead},
    description='For a batch of loki-subtract: a row per row of role sample '
    'whose I(Q) is done in a batch of loki-iofq, such as one of measured-runs '
    'or combined, keyed as there, with its name. sample is that I(Q). The runs '
    'of the sequence of the row state its can in the column can of the batch of '
    'the runs; a run without a sequence is one of its own. background is the '
    'I(Q) of the row of the can in a batch whose rows state no sequence, such '
    'as one of measured-runs, and of the one row of the sequence of the can in '
    'a batch of combined; can is the key of that row. The row is incomplete if '
    'there is no such row or several, until it is done, if no can is stated or '
    'several are, and if the can is in the sequence of the sample.',
)
"""A row per sample done in a batch of I(Q), made by :func:`subtracted`."""
SOURCES = {
    'runs': RUNS,
    'measured-runs': MEASURED_RUNS,
    'combined': COMBINED,
    'subtracted': SUBTRACTED,
}
"""The sources of LoKI's batches, by name."""
STAGED = frozenset({IOFQ.name})
"""
The specs whose batches run through one stage, so that what does not depend on the
run, such as the monitors of the empty beam, is computed once.
"""
