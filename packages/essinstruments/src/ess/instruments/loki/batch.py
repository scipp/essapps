# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``runs`` reads the files table and makes the batch of the runs. ``measured-runs``
and ``subtracted`` read that batch, so a role, a sample or a can that a person
edits there reaches the rows that they make later. Every source keys a row by
the key of its run in the batch of the runs.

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

from .specs import IOFQ, IofQ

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


class RunsRead(BaseModel):
    run: RunFile
    role: Role | None
    sample: str | None


class MeasuredFills(BaseModel):
    run: RunFile
    transmission: TransmissionRunFile


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']


class SamplesRead(BaseModel):
    role: Role | None
    sample: str | None
    can: str | None


class IofQRead(BaseModel):
    iofq: Referenced[IofQ]


class SubtractedFills(BaseModel):
    sample: Referenced[IofQ]
    background: Referenced[IofQ]


class SubtractedNotes(BaseModel):
    name: str | None
    can: str | None


def per_run(files: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per raw run, in the order measured, with the title of its
    file as ``name``, and its role, sample and can from its metadata.

    A row is keyed by its run, or by the file where two files have the same run,
    such as a run ingested twice::

        #               run    title  role    sample  can
        # file
        # pid:p/70004  70004  water  sample  water   70001

    makes::

        #        run          name   role    sample  can
        # key
        # 70004  pid:p/70004  water  sample  water   70001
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
            **{name: files[name].map(_text) for name in ('role', 'sample', 'can')},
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


def subtracted(runs: pd.DataFrame, iofq: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per sample run of ``runs``, the batch of the runs, whose I(Q)
    is done in ``iofq``, a batch of I(Q), with that I(Q) and the I(Q) of its
    can. The column ``can`` refers to the can by its run number, the key of
    the can's row::

        # runs:                              iofq:
        #        role        sample  can            iofq
        # key                                key
        # 70001  background  can     <NA>    70001  r1.iofq
        # 70004  sample      water   70001   70004  r4.iofq

    makes::

        #        name   can    sample   background
        # key
        # 70004  water  70001  r4.iofq  r1.iofq

    ``background`` is empty while the can's row is not done, and if the sample
    run names no can.
    """
    done = iofq['iofq'].dropna().to_dict()
    role = runs['role'].fillna('')
    samples = runs[(role == 'sample') & runs.index.isin(list(done))]
    can = samples['can'].map(_text)
    return pd.DataFrame(
        {
            'name': samples['sample'],
            'can': can,
            'sample': samples.index.map(done),
            'background': can.map(done),
        },
        index=samples.index,
    )


def _text(value: object) -> str | None:
    """``value`` as text, ``None`` if it is empty."""
    return None if value is None or pd.isna(value) or value == '' else str(value)


def run_range(table: pd.DataFrame) -> str:
    """
    Returns the first and the last run of ``table``, a batch table keyed by run
    number, such as ``'runs 60301\N{EN DASH}60327'``. A key that is no run
    number, such as a file where two files have the same run, is left out.
    """
    runs = sorted(int(key) for key in table.index if key.isdigit())
    if not runs:
        return 'no runs'
    return (
        f'run {runs[0]}' if len(runs) == 1 else f'runs {runs[0]}\N{EN DASH}{runs[-1]}'
    )


def _measured(key: str) -> tuple[int, str]:
    """Orders keys by run number, keys that are no run number last."""
    return (int(key), '') if key.isdigit() else (sys.maxsize, key)


RUNS = RowSource(
    per_run,
    fills=RunFills,
    notes=RunNotes,
    reads={'files': FilesTable(metadata=('run', 'title', 'role', 'sample', 'can'))},
    description='The batch of the runs: a row per raw run, in the order '
    'measured, keyed by its run number, or by its file if two files have the '
    'same run. name is the title of the file. role, sample and can are taken '
    'from the metadata of the file when the row is added; a person edits '
    'them in the batch.',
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
    'name has no transmission run.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    reads={'runs': SamplesRead, 'iofq': IofQRead},
    description='For a batch of loki-subtract: a row per run of role sample in '
    'the batch of the runs whose I(Q) is done in a batch of loki-iofq, such as '
    'one of measured-runs, keyed by its run number. sample is that I(Q). '
    'background is the I(Q) of the can whose run number the column can of the '
    'batch of the runs holds, once the row of the can is done in the batch of '
    'I(Q); until then the row is incomplete, and so is a sample run without a '
    'can.',
)
"""A row per sample run done in a batch of I(Q), made by :func:`subtracted`."""
SOURCES = {
    'runs': RUNS,
    'measured-runs': MEASURED_RUNS,
    'subtracted': SUBTRACTED,
}
"""The sources of LoKI's batches, by name."""
STAGED = frozenset({IOFQ.name})
"""
The specs whose batches run through one stage, so that what does not depend on the
run, such as the monitors of the empty beam, is computed once.
"""
