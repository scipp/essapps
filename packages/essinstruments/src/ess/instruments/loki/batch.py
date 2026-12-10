# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``essbatch`` reads them from the application, ``-a ess.instruments.loki.app:LOKI``,
and one source by its name, such as ``essbatch -a ... rows measured-runs``.
"""

import sys
from collections import Counter
from typing import Literal

import pandas as pd
from ess.batch import RowSource
from ess.batch.table import KEY, NAME
from pydantic import BaseModel

from ess.spec import Referenced, RunFile, TransmissionRunFile

from .specs import IOFQ, IofQ


class MeasuredFills(BaseModel):
    run: RunFile
    transmission: TransmissionRunFile


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']


class RawFills(BaseModel):
    run: RunFile


class RawNotes(BaseModel):
    name: str | None
    sample: str | None


class SubtractedFills(BaseModel):
    sample: Referenced[IofQ]
    background: Referenced[IofQ]


class SubtractedNotes(BaseModel):
    name: str | None
    can: str | None


class SubtractedReads(BaseModel):
    iofq: Referenced[IofQ]


def pair_by_sample(files: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per run of role sample or background, with its role and the
    last transmission run of its sample.

    Files with this metadata::

        #        run  role          sample
        # file
        # run:1    1  sample        water
        # run:2    2  transmission  water
        # run:3    3  transmission  water

    make one row, keyed by the run::

        #      name   role    run    transmission
        # key
        # 1    water  sample  run:1  run:3

    A can is a run of role ``background``, and its sample is the name of the can.
    """
    # A file source lists files in no promised order, and the last transmission
    # run must not depend on it.
    files = _in_order_measured(files)
    of_sample = files[(files['role'] == 'transmission') & files['sample'].notna()]
    transmission = dict(zip(of_sample['sample'], of_sample.index, strict=True))
    measured = files[files['role'].isin(['sample', 'background'])]
    rows = pd.DataFrame(
        {
            'name': measured['sample'].map(_text),
            'role': measured['role'],
            'run': measured.index,
            'transmission': measured['sample'].map(transmission),
        },
        index=measured.index,
    )
    return rows.set_axis(_keys(measured))


def per_run(files: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per raw run, in the order measured, with no role needed.

    A row is keyed by its run, or by the file where two files have the same run,
    such as a run ingested twice. ``NAME``, shown on the page and in the plot,
    is the file's ``title``.
    """
    files = _in_order_measured(files)
    runs = Counter(files['run'].dropna().map(str))
    keys = [
        str(run) if runs[str(run)] == 1 else file for file, run in files['run'].items()
    ]
    rows = pd.DataFrame(
        {
            NAME: files['title'].map(_text),
            'sample': files['sample'].map(_text),
            'run': files.index,
        },
        index=files.index,
    )
    return rows.set_axis(pd.Index(keys, name=KEY))


def subtracted(files: pd.DataFrame, read: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per sample run whose I(Q) is in ``read``, the I(Q) of the
    rows done of a batch of I(Q), with its I(Q) and that of its can, for a
    batch of ``loki-subtract``.

    The role, the sample and the can of a run are read from the files now. A
    file of role sample names its can by the can's run number::

        #            run  role    sample  can
        # file
        # run:70004  70004  sample  water   70001

    with ``read`` holding ``'r4.iofq'`` at ``70004`` and ``'r1.iofq'`` at
    ``70001``, make one row, keyed by the run::

        #        name   can    sample   background
        # key
        # 70004  water  70001  r4.iofq  r1.iofq

    ``background`` is empty while the can has no row in ``read``, and if the
    sample run names no can.
    """
    iofq = read['iofq'].to_dict()
    files = _in_order_measured(files)
    files = files.set_axis(_keys(files))
    samples = files[(files['role'] == 'sample') & files.index.isin(list(iofq))]
    can = samples['can'].map(lambda can: None if can in (None, '') else str(can))
    return pd.DataFrame(
        {
            'name': samples['sample'].map(_text),
            'can': can,
            'sample': samples.index.map(iofq),
            'background': can.map(iofq),
        },
        index=samples.index,
    )


def _text(value: object) -> str | None:
    """``value`` as text, ``None`` if it is ``None``."""
    return None if value is None else str(value)


def _keys(files: pd.DataFrame) -> pd.Index:
    """The key of the row of each file: its run, else the file."""
    keys = [file if run is None else str(run) for file, run in files['run'].items()]
    return pd.Index(keys, name=KEY)


def _in_order_measured(files: pd.DataFrame) -> pd.DataFrame:
    """``files`` by run number, then the files without one, by file."""

    def position(item: tuple[str, object]) -> tuple[int, str]:
        file, run = item
        return (int(str(run)), '') if str(run).isdigit() else (sys.maxsize, file)

    ordered = sorted(files['run'].items(), key=position)
    return files.loc[[file for file, _ in ordered]]


RAW_RUNS = RowSource(
    per_run,
    fills=RawFills,
    notes=RawNotes,
    metadata=('run', 'title', 'sample'),
    description='A row per raw run, keyed by its run number, with no pairing '
    'and no role needed; for the bank histogram.',
)
"""A row per raw run, made by :func:`per_run`."""
MEASURED_RUNS = RowSource(
    pair_by_sample,
    fills=MeasuredFills,
    notes=MeasuredNotes,
    metadata=('run', 'role', 'sample'),
    description='A row per run of role sample or background in files.csv, keyed '
    'by its run number, with its role. Its transmission is the run of role '
    'transmission whose sample in files.csv is that of the run; of several, the '
    'one with the highest run number, whether measured before or after the run. '
    'A run without a sample name has no transmission run. For a batch of I(Q), '
    'of which a batch of loki-subtract reads the I(Q) of a sample and of a can.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    metadata=('run', 'role', 'sample', 'can'),
    reads=SubtractedReads,
    description='For a batch of loki-subtract: a row per run of role sample in '
    'files.csv whose I(Q) is done in the batch of loki-iofq that it reads, such '
    'as one of measured-runs, keyed by its run number. sample is that I(Q). '
    'background is the I(Q) of the can that the column can of files.csv names '
    'by its run number, once the row of the can is done in the batch read; until '
    'then the row is incomplete, and so is a sample run that names no can.',
)
"""A row per sample run done in a batch of I(Q), made by :func:`subtracted`."""
SOURCES = {
    'measured-runs': MEASURED_RUNS,
    'raw-runs': RAW_RUNS,
    'subtracted': SUBTRACTED,
}
"""The sources of LoKI's batches, by name."""
STAGED = frozenset({IOFQ.name})
"""
The specs whose batches run through one stage, so that what does not depend on the
run, such as the monitors of the empty beam, is computed once.
"""
