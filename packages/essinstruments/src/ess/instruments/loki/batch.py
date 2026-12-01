# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's row sources for :mod:`ess.batch`. It needs the extra ``[loki-app]``.

``essbatch`` accepts them as ``-s ess.instruments.loki.batch:SOURCES``, and one
source by its name, such as ``essbatch -s ... rows sample-runs``.
"""

import functools
import sys
from collections import Counter
from collections.abc import Collection, Sequence
from typing import Literal

import pandas as pd
from ess.batch import FileInfo, RowSource
from ess.batch.table import KEY, NAME, cell_of

from ess.spec import OutputRef

from .specs import IOFQ

Role = Literal['sample', 'background']
"""The role of a run that :func:`pair_by_sample` makes rows of."""


def pair_by_sample(
    files: Sequence[FileInfo], roles: Collection[Role] = ('sample',)
) -> pd.DataFrame:
    """
    Returns a row per run of one of ``roles``, with the last transmission run of
    its sample, and with several roles a note column ``role``.

    Files with this metadata::

        {'run': 1, 'role': 'sample', 'sample': 'water'}
        {'run': 2, 'role': 'transmission', 'sample': 'water'}
        {'run': 3, 'role': 'transmission', 'sample': 'water'}

    make one row, keyed by the run::

        {'1': {'name': 'water', 'run': <file of run 1>,
               'transmission': <file of run 3>}}

    A can is a run of role ``background``, and its sample is the name of the can.
    """
    # A file source lists files in no promised order, and the last transmission
    # run must not depend on it.
    files = sorted(files, key=_measured)
    transmissions: dict[object, str] = {}
    for f in files:
        if f.metadata.get('role') == 'transmission' and 'sample' in f.metadata:
            transmissions[f.metadata['sample']] = cell_of(f.ref)
    rows = []
    for f in files:
        if (role := f.metadata.get('role')) not in roles:
            continue
        name = f.metadata.get('sample')
        rows.append(
            {
                KEY: _key(f),
                'name': None if name is None else str(name),
                'role': role,
                'run': cell_of(f.ref),
                'transmission': transmissions.get(name),
            }
        )
    roles_column = ['role'] if len(roles) > 1 else []
    columns = [KEY, 'name', *roles_column, 'run', 'transmission']
    frame = pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)
    return frame.astype({'name': 'string'} | dict.fromkeys(roles_column, 'string'))


def per_run(files: Sequence[FileInfo]) -> pd.DataFrame:
    """
    Returns a row per raw run, in the order measured, with no role needed.

    A row is keyed by its run, or by the file where two files have the same run,
    such as a run ingested twice. ``NAME``, shown on the page and in the plot,
    is the file's ``title``.
    """
    runs = Counter(str(f.metadata['run']) for f in files if 'run' in f.metadata)

    def key(f: FileInfo) -> str:
        run = str(f.metadata.get('run'))
        return run if runs[run] == 1 else f.ref.file

    rows = [
        {
            KEY: key(f),
            NAME: f.metadata.get('title'),
            'sample': f.metadata.get('sample'),
            'run': cell_of(f.ref),
        }
        for f in sorted(files, key=_measured)
    ]
    columns = [KEY, NAME, 'sample', 'run']
    frame = pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)
    return frame.astype({NAME: 'string', 'sample': 'string'})


def subtracted(files: Sequence[FileInfo], read: pd.DataFrame) -> pd.DataFrame:
    """
    Returns a row per sample run that is done in ``read``, the result table of
    a batch of I(Q), with its I(Q) and that of its can, for a batch of
    ``loki-subtract``.

    The role, the sample and the can of a run are read from the files now. A
    file of role sample names its can by the can's run number::

        {'run': 70004, 'role': 'sample', 'sample': 'water', 'can': '70001'}

    with the rows ``70004`` and ``70001`` of ``read`` done, as records ``r4`` and
    ``r1``, make one row, keyed by the run::

        {'70004': {'name': 'water', 'can': '70001',
                   'sample': 'r4.iofq', 'background': 'r1.iofq'}}

    ``background`` is empty while the can has no row done in ``read``, and if
    the sample run names no can.
    """
    done = read[read['status'] == 'done']
    iofq = {
        key: str(OutputRef(record=r, output='iofq'))
        for key, r in done['record'].items()
    }
    rows = []
    for f in sorted(files, key=_measured):
        key = _key(f)
        if f.metadata.get('role') != 'sample' or key not in iofq:
            continue
        can = f.metadata.get('can')
        can = None if can in (None, '') else str(can)
        name = f.metadata.get('sample')
        rows.append(
            {
                KEY: key,
                'name': None if name is None else str(name),
                'can': can,
                'sample': iofq[key],
                'background': iofq.get(can),
            }
        )
    columns = [KEY, 'name', 'can', 'sample', 'background']
    frame = pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)
    return frame.astype({'name': 'string', 'can': 'string'})


def _key(f: FileInfo) -> str:
    """The key of the row of a file: its run, else the file."""
    return str(f.metadata.get('run', f.ref.file))


def _run_number(f: FileInfo) -> int | None:
    """The run number of a file, ``None`` if its run is not a number."""
    run = str(f.metadata.get('run', ''))
    return int(run) if run.isdigit() else None


def _measured(f: FileInfo) -> tuple[int, str]:
    """The order measured: by run number, then files without one, by identity."""
    run = _run_number(f)
    return (sys.maxsize, f.ref.file) if run is None else (run, '')


SAMPLE_RUNS = RowSource(
    pair_by_sample,
    source_columns=('run', 'transmission'),
    description='A row per run of role sample in files.csv, keyed by its run '
    'number. Its transmission is the run of role transmission whose sample in '
    'files.csv is that of the sample run; of several, the one with the highest '
    'run number, whether measured before or after the sample run. A sample run '
    'without a sample name has no transmission run.',
)
"""A row per sample run, paired by :func:`pair_by_sample`."""
CAN_RUNS = RowSource(
    functools.partial(pair_by_sample, roles=('background',)),
    source_columns=('run', 'transmission'),
    description='A row per can: a run of role background in files.csv, keyed by '
    'its run number. Its transmission is the run of role transmission whose sample '
    'in files.csv is that of the can run; of several, the one with the highest run '
    'number.',
)
"""A row per can run, paired by :func:`pair_by_sample`."""
RAW_RUNS = RowSource(
    per_run,
    source_columns=('run',),
    description='A row per raw run, keyed by its run number, with no pairing '
    'and no role needed; for the bank histogram.',
)
"""A row per raw run, made by :func:`per_run`."""
MEASURED_RUNS = RowSource(
    functools.partial(pair_by_sample, roles=('sample', 'background')),
    source_columns=('run', 'transmission'),
    description='A row per run of role sample or background in files.csv, keyed '
    'by its run number, with its role. Its transmission is paired as for '
    'sample-runs. For a batch of I(Q) without background, of which a batch of '
    'loki-subtract reads the I(Q) of a sample and of a can.',
)
"""A row per sample run and can run, paired by :func:`pair_by_sample`."""
SUBTRACTED = RowSource(
    subtracted,
    source_columns=('sample', 'background'),
    reads=IOFQ.name,
    description='For a batch of loki-subtract: a row per run of role sample in '
    'files.csv whose I(Q) is done in the batch of loki-iofq that it reads, such '
    'as one of measured-runs, keyed by its run number. sample is that I(Q). '
    'background is the I(Q) of the can that the column can of files.csv names '
    'by its run number, once the row of the can is done in the batch read; until '
    'then the row is incomplete, and so is a sample run that names no can.',
)
"""A row per sample run done in a batch of I(Q), made by :func:`subtracted`."""
SOURCES = {
    'sample-runs': SAMPLE_RUNS,
    'can-runs': CAN_RUNS,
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
