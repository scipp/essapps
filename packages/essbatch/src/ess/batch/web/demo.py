# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The batch page on fake SANS-shaped runs and a fake I(Q) reduction, for
working on the page. ``python -m ess.batch.web.demo --help`` lists the options.

A local workspace opened with no batch gets a chain of two batches, as LoKI's
(:mod:`ess.instruments.loki.app`): "I(Q)" of every sample run and can run, and
"Subtracted" of every sample run minus its can, whose row source reads "I(Q)".
With ``--arrive``, both follow.

Each sample run holds the size of its particles and the scattering of its can,
so the curves of samples differ, and a subtracted curve is close to the
scattering of the particles alone. Three samples have no transmission run, one
sample run holds no events and fails, and a reduction of I(Q) takes 0.3 to 1 s.
One of the two cans arrives after three samples in it, so their rows in
"Subtracted" wait for it.
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import sys
import tempfile
import time
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NamedTuple

import numpy as np
import pandas as pd
import scipp as sc
from pydantic import BaseModel, Field

from ess.apps import Client
from ess.apps.folder import write_files_table
from ess.apps.testing import StagedFunction, read_file
from ess.spec import (
    OutputRef,
    Referenced,
    RunFile,
    TransmissionRunFile,
    WorkflowSpec,
    function_binding,
)

from .. import (
    App,
    CorrectedFiles,
    FileInfo,
    FirstBatch,
    FolderDefinitions,
    Header,
    RowSource,
    WorkspaceHeader,
    file_sources,
    open_workspace,
    plots,
    read_workspace_header,
    write_workspace_header,
)
from ..table import KEY, cell_of
from ..workspaces import WORKSPACE_FILE
from . import create_app, pages_of, serve
from .api import every

if TYPE_CHECKING:
    from ess.apps.scicat import Catalogue


class Wavelength(BaseModel):
    start: float = Field(default=2.0, gt=0, title='From (Å)')
    stop: float = Field(default=12.0, gt=0, title='To (Å)')


class LinearQ(BaseModel):
    spacing: Literal['linear'] = Field(default='linear', title='Linear')
    q_min: float = Field(default=0.004, gt=0, title='Q min (1/Å)')
    q_max: float = Field(default=0.4, gt=0, title='Q max (1/Å)')
    bins: int = Field(default=120, ge=2, title='Bins')


class LogQ(BaseModel):
    spacing: Literal['log'] = Field(default='log', title='Logarithmic')
    q_min: float = Field(default=0.004, gt=0, title='Q min (1/Å)')
    q_max: float = Field(default=0.4, gt=0, title='Q max (1/Å)')
    per_decade: int = Field(default=30, ge=2, title='Bins per decade')


class Corrections(BaseModel):
    solid_angle: bool = Field(default=True, title='Solid angle')
    normalize_by: Literal['monitor', 'proton charge'] = Field(
        default='monitor', title='Normalise by'
    )
    banks: list[int] = Field(default=[0, 1, 2, 3], title='Detector banks')


class IofQ(BaseModel, arbitrary_types_allowed=True):
    """I(Q) of a run, with the run number of its file."""

    intensity: sc.DataArray
    run: str


class IofQParams(BaseModel):
    wavelength: Wavelength = Field(default_factory=Wavelength, title='Wavelength range')
    q_binning: Annotated[
        LinearQ | LogQ, Field(discriminator='spacing', title='Q binning')
    ] = LogQ()
    corrections: Corrections = Field(default_factory=Corrections)
    run: RunFile = Field(title='Run', description='A sample or a can.')
    transmission: TransmissionRunFile = Field(title='Transmission run')
    thickness: Annotated[float, Field(gt=0, title='Thickness (mm)')] = 1.0


class IofQOutputs(BaseModel):
    iofq: IofQ = Field(title='I(Q)')


IOFQ = WorkflowSpec(
    name='demo-iofq',
    version=2,
    title='I(Q) demo',
    description='A fake SANS reduction to I(Q) of one run, a sample or a can. '
    'demo-subtract subtracts the I(Q) of a can from that of a sample.',
    params=IofQParams,
    outputs=IofQOutputs,
)


class SubtractParams(BaseModel):
    sample: Referenced[IofQ] = Field(
        title='Sample I(Q)', description='The I(Q) of the sample, of demo-iofq.'
    )
    background: Referenced[IofQ] = Field(
        title='Can I(Q)',
        description='The I(Q) of the can, of demo-iofq, with the same Q bins as '
        'the sample.',
    )


SUBTRACT = WorkflowSpec(
    name='demo-subtract',
    version=1,
    title='Subtract the can',
    description='The I(Q) of a sample minus the I(Q) of its can, two records of '
    'demo-iofq.',
    params=SubtractParams,
    outputs=IofQOutputs,
)


class Marks(BaseModel):
    """What a person may correct about a run."""

    role: Literal['sample', 'transmission', 'background'] | None = None
    sample: str | None = Field(default=None, title='Sample name')
    can: str | None = Field(
        default=None,
        title='Can run',
        description='For a sample run: the run number of the can to subtract.',
    )


def _edges(binning: LinearQ | LogQ) -> np.ndarray:
    if isinstance(binning, LinearQ):
        return np.linspace(binning.q_min, binning.q_max, binning.bins + 1)
    decades = np.log10(binning.q_max / binning.q_min)
    n = max(2, round(decades * binning.per_decade))
    return np.geomspace(binning.q_min, binning.q_max, n + 1)


def _sphere(q: np.ndarray, radius: float) -> np.ndarray:
    x = q * radius
    return (3 * (np.sin(x) - x * np.cos(x)) / x**3) ** 2


def scattering(q: np.ndarray, run: dict[str, Any]) -> np.ndarray:
    """
    The I(Q) in 1/cm that a run of the demo would measure without noise, from
    the content of its file: that of its can, plus its particles if it holds any.
    """
    level = run['incoherent'] + run['rise'] * (0.01 / q) ** 2
    if 'radius' in run:
        level = level + run['scale'] * _sphere(q, run['radius'])
    return level


def _reduce(params: IofQParams) -> IofQOutputs:
    run = read_file(params.run)
    transmission = read_file(params.transmission)['transmission']
    rng = np.random.default_rng(run['run'])
    time.sleep(rng.uniform(0.3, 1.0))
    if run['events'] == 0:
        raise RuntimeError(
            f'run {run["run"]} holds no neutron events: was the shutter closed?'
        )
    edges = _edges(params.q_binning)
    q = (edges[:-1] + edges[1:]) / 2
    corrections = params.corrections
    flux = (params.wavelength.stop - params.wavelength.start) * len(corrections.banks)
    # Few enough counts that the error bars show at high Q.
    counts = run['events'] * flux / 80_000 * q**-1.2 * transmission
    level = scattering(q, run)
    if not corrections.solid_angle:
        level = level * (1 + 8 * q)
    if corrections.normalize_by == 'proton charge':
        level = level * 1.07
    measured = rng.poisson(np.maximum(level * counts, 1.0)).astype(float)
    norm = counts * params.thickness
    intensity = sc.DataArray(
        sc.array(
            dims=['Q'],
            values=measured / norm,
            variances=np.maximum(measured, 1.0) / norm**2,
            unit='1/cm',
        ),
        coords={'Q': sc.array(dims=['Q'], values=edges, unit='1/angstrom')},
    )
    return IofQOutputs(iofq=IofQ(intensity=intensity, run=str(run['run'])))


def _subtract(params: SubtractParams) -> IofQOutputs:
    sample, can = params.sample, params.background
    return IofQOutputs(
        iofq=IofQ(intensity=sample.intensity - can.intensity, run=sample.run)
    )


def pair_by_sample(files: Sequence[FileInfo]) -> pd.DataFrame:
    """
    A row per sample run and can run, keyed by its run number, with the
    transmission run of the same sample or can. The name and the role are notes.
    """
    transmission = {
        f.metadata.get('sample'): cell_of(f.ref)
        for f in files
        if f.metadata.get('role') == 'transmission'
    }
    rows = [
        {
            KEY: str(f.metadata['run']),
            'name': str(f.metadata.get('sample')),
            'role': role,
            'run': cell_of(f.ref),
            'transmission': transmission.get(f.metadata.get('sample')),
        }
        for f in files
        if (role := f.metadata.get('role')) in ('sample', 'background')
    ]
    columns = [KEY, 'name', 'role', 'run', 'transmission']
    return pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)


def subtracted(files: Sequence[FileInfo], read: pd.DataFrame) -> pd.DataFrame:
    """
    A row per sample run that is done in ``read``, the result table of a batch
    of I(Q), keyed by its run number, with its I(Q) and that of the can that
    its column ``can`` names by run number. The name and the can are notes.

    ``background`` is empty while the can has no row done in ``read``.
    """
    done = read[read['status'] == 'done']
    iofq = {
        key: str(OutputRef(record=r, output='iofq'))
        for key, r in done['record'].items()
    }
    rows = []
    for f in files:
        key = str(f.metadata['run'])
        if f.metadata.get('role') != 'sample' or key not in iofq:
            continue
        can = f.metadata.get('can') or None
        rows.append(
            {
                KEY: key,
                'name': str(f.metadata.get('sample')),
                'can': can,
                'sample': iofq[key],
                'background': iofq.get(can),
            }
        )
    columns = [KEY, 'name', 'can', 'sample', 'background']
    return pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)


DEMO_APP = App(
    title=IOFQ.title,
    bindings=[StagedFunction(IOFQ, _reduce), function_binding(SUBTRACT, _subtract)],
    sources={
        'measured-runs': RowSource(
            pair_by_sample, source_columns=('run', 'transmission')
        ),
        'subtracted': RowSource(
            subtracted, source_columns=('sample', 'background'), reads=IOFQ.name
        ),
    },
    staged={IOFQ.name},
    first={
        'local': [
            FirstBatch(
                source='measured-runs',
                spec=IOFQ,
                title='I(Q)',
                parameter_columns=['thickness'],
            ),
            FirstBatch(source='subtracted', spec=SUBTRACT, title='Subtracted'),
        ]
    },
    marks=Marks,
    draw={
        name: plots.draw('iofq', 'I(Q)', lambda iofq: iofq.intensity)
        for name in (IOFQ.name, SUBTRACT.name)
    },
)
"""
The demo. A workspace opened with no batch gets the batch "I(Q)" of the sample
and can runs with a transmission run, with a column of thickness, and the batch
"Subtracted" that reads it.
"""


CANS = {
    # name: incoherent level in 1/cm, low-Q rise in 1/cm at Q = 0.01/Å
    'D2O buffer': (0.05, 0.002),
    'H2O buffer': (0.25, 0.004),
}
SAMPLES = (
    # name, particle radius in Å, contrast scale, can
    ('SDS 10 mM in D2O', 20, 0.6, 'D2O buffer'),
    ('SDS 50 mM in D2O', 21, 2.4, 'D2O buffer'),
    ('CTAB micelles', 26, 1.8, 'D2O buffer'),
    ('Silica 20 nm', 100, 40.0, 'H2O buffer'),
    ('Silica 50 nm', 250, 90.0, 'H2O buffer'),
    ('Polystyrene latex', 300, 120.0, 'H2O buffer'),
    ('Lysozyme 5 mg/ml', 16, 0.4, 'D2O buffer'),
    ('Lysozyme 10 mg/ml', 16, 0.8, 'D2O buffer'),
    ('BSA 20 mg/ml', 30, 1.5, 'D2O buffer'),
    ('Apoferritin', 60, 6.0, 'D2O buffer'),
    ('P123 at 25 °C', 45, 3.0, 'D2O buffer'),
    ('P123 at 40 °C', 70, 7.0, 'D2O buffer'),
    ('Pluronic F127', 55, 4.5, 'D2O buffer'),
    ('Gold nanoparticles 10 nm', 50, 12.0, 'H2O buffer'),
    ('DOPC liposomes', 150, 20.0, 'D2O buffer'),
    ('DPPC liposomes', 170, 24.0, 'D2O buffer'),
    ('Cellulose nanocrystals', 80, 9.0, 'H2O buffer'),
    ('Casein micelles', 120, 30.0, 'H2O buffer'),
    ('Water-in-oil microemulsion', 40, 5.0, 'D2O buffer'),
    ('PS-PI block copolymer', 90, 15.0, 'D2O buffer'),
    ('Nanodiscs MSP1D1', 45, 2.2, 'D2O buffer'),
    ('Detector check', 30, 1.0, 'H2O buffer'),
)
_NO_TRANSMISSION = {'SDS 50 mM in D2O', 'Apoferritin', 'Casein micelles'}
_NO_EVENTS = 'Detector check'
_LATE_CAN = 'H2O buffer'
_LATE_CAN_WITH = 7
"""The group in which the late can arrives: that of the seventh sample."""
_EVENTS = 2_000_000
FIRST_RUN = 60301
AT_START = 3
"""How many samples exist at the start with ``--arrive``."""


class Run(NamedTuple):
    """A run of the demo's experiment."""

    number: int
    content: dict[str, Any]
    """The content of its file."""
    role: Literal['sample', 'transmission', 'background']
    sample: str
    """The name of its sample, or of the can."""
    can: int | None = None
    """For a sample run: the run number of its can."""


def measurements(samples: int = len(SAMPLES)) -> list[list[Run]]:
    """
    The runs in groups that arrive together: the can D2O buffer, then each of
    the first ``samples`` samples with its transmission run if it has one. The
    can H2O buffer arrives with the seventh sample, or with the last if there
    are fewer. A can has a transmission run. Beyond :data:`SAMPLES`, the
    samples repeat, named ``#2``, ``#3``...
    """

    def can(name: str) -> list[Run]:
        incoherent, rise = CANS[name]
        content = {'incoherent': incoherent, 'rise': rise, 'events': _EVENTS}
        return [
            Run(0, content, 'background', name),
            Run(0, {'transmission': 0.97}, 'transmission', name),
        ]

    can_of: dict[str, str] = {}
    planned = [can('D2O buffer')]
    for i in range(samples):
        kind, radius, scale, its_can = SAMPLES[i % len(SAMPLES)]
        repeat = i // len(SAMPLES)
        name = f'{kind} #{repeat + 1}' if repeat else kind
        can_of[name] = its_can
        incoherent, rise = CANS[its_can]
        content = {
            'radius': radius,
            'scale': scale,
            'incoherent': incoherent,
            'rise': rise,
            'events': 0 if kind == _NO_EVENTS else _EVENTS,
        }
        group = [Run(0, content, 'sample', name)]
        if kind not in _NO_TRANSMISSION:
            content = {'transmission': 0.95 - 0.01 * (i % 9)}
            group.append(Run(0, content, 'transmission', name))
        planned.append(group)
    late = min(_LATE_CAN_WITH, samples)
    planned[late] = can(_LATE_CAN) + planned[late]
    numbers = itertools.count(FIRST_RUN)
    groups = [[r._replace(number=next(numbers)) for r in group] for group in planned]
    cans = {r.sample: r.number for g in groups for r in g if r.role == 'background'}
    return [
        [
            r._replace(can=cans[can_of[r.sample]]) if r.role == 'sample' else r
            for r in group
        ]
        for group in groups
    ]


DEMO_PID_PREFIX = '20.500.12269'
"""The prefix of the catalogue identifiers of the demo's runs, that of ESS."""


def measure(directory: Path, runs: Sequence[Run]) -> None:
    """
    Writes the file of each of ``runs`` that does not exist yet, and replaces
    ``files.csv`` with a table of ``runs``. Each run has a catalogue
    identifier, as a raw file at ESS has. A sample run names its can by run
    number in the column ``can``, also before the can arrives.
    """
    rows = []
    for run, content, role, sample, can in runs:
        path = directory / f'{run}.json'
        if not path.exists():
            path.write_text(json.dumps({'run': run, **content}))
        rows.append(
            {
                'file': path.name,
                'run': run,
                'pid': f'{DEMO_PID_PREFIX}/demo-run-{run}',
                'role': role,
                'sample': sample,
                'can': can,
            }
        )
    write_files_table(directory, rows)


def open_demo(
    directory: Path, *, samples: int = len(SAMPLES)
) -> tuple[Client, CorrectedFiles, FolderDefinitions, WorkspaceHeader]:
    """
    A client of the demo's workspace in ``directory``, its file source, the
    folder's definitions, and its header. A folder without ``files.csv`` gets
    the runs of ``samples`` samples, and one without ``workspace.json`` a local
    workspace of the proposal ``local``.
    """
    if not (directory / 'files.csv').exists():
        runs = [run for group in measurements(samples) for run in group]
        measure(directory, runs)
    if not (directory / WORKSPACE_FILE).exists():
        write_workspace_header(directory, WorkspaceHeader(Header('Demo')))
    header = read_workspace_header(directory)
    opened = open_workspace(
        directory, header, DEMO_APP.bindings, allowed=file_sources(['local'])
    )
    return *opened, header


def fake_catalogue(proposal: str) -> Catalogue:
    """
    A SciCat in memory, from scitacean's fakes, with ``proposal`` and its
    principal investigator. It forgets the published datasets at a restart.
    """
    from scitacean import model
    from scitacean.testing.client import FakeClient
    from scitacean.testing.transfer import FakeFileTransfer

    from ess.apps.scicat import Catalogue

    scicat = FakeClient.without_login(
        url='https://scicat.invalid/api/v3', file_transfer=FakeFileTransfer()
    )
    scicat.proposals[proposal] = model.DownloadProposal(
        proposalId=proposal,
        title='Micelles and nanoparticles in solution',
        email='useroffice@example.org',
        ownerGroup=proposal,
        pi_firstname='Ada',
        pi_lastname='Lovelace',
        pi_email='ada.lovelace@example.org',
    )
    return Catalogue(client=scicat, instrument='demo')


def main() -> None:
    parser = argparse.ArgumentParser(description='Serve the batch page demo.')
    parser.add_argument('directory', type=Path, nargs='?', help='the workspace')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument(
        '--arrive',
        type=float,
        metavar='SECONDS',
        help='a sample every SECONDS, into batches that follow',
    )
    parser.add_argument(
        '--samples',
        type=int,
        default=len(SAMPLES),
        metavar='N',
        help=f'the samples of a new folder ({len(SAMPLES)})',
    )
    parser.add_argument(
        '--start',
        type=int,
        metavar='M',
        help=f'with --arrive: the samples there at the start ({AT_START})',
    )
    parser.add_argument(
        '--interval',
        type=float,
        default=5.0,
        metavar='SECONDS',
        help='a step of Follow every SECONDS (5)',
    )
    parser.add_argument(
        '--fake-catalogue',
        action='store_true',
        help='publish to a SciCat in memory (needs the extra scicat)',
    )
    args = parser.parse_args()
    if args.start is not None and args.arrive is None:
        parser.error('--start goes with --arrive')
    directory = args.directory
    if directory is None:
        directory = Path(tempfile.mkdtemp(prefix='essapps-web-demo-'))
    directory.mkdir(parents=True, exist_ok=True)
    if args.arrive is not None and (directory / 'files.csv').exists():
        parser.exit(1, f'--arrive needs a new folder; {directory} has runs\n')
    sys.stdout.write(f'folder {directory}\n')
    sys.stdout.flush()
    plan = []
    app = DEMO_APP
    if args.arrive is not None:
        first = [dataclasses.replace(b, follow=True) for b in app.first['local']]
        app = dataclasses.replace(app, first={'local': first})
        groups = measurements(args.samples)
        # The first group holds a can and no sample.
        start = 1 + (AT_START if args.start is None else args.start)
        arrived = [run for group in groups[:start] for run in group]
        measure(directory, arrived)

        def arrive(group: list[Run]) -> None:
            arrived.extend(group)
            measure(directory, arrived)

        plan = [partial(arrive, g) for g in groups[start:]]
    try:
        client, files, definitions, header = open_demo(directory, samples=args.samples)
    except ValueError as error:  # such as definitions of another format
        raise SystemExit(str(error)) from None
    with client, every(args.arrive or 0, plan):
        pages = pages_of(
            app,
            client,
            files,
            definitions,
            header,
            interval=args.interval,
            catalogue=fake_catalogue if args.fake_catalogue else None,
        )
        serve(create_app(pages), port=args.port)


if __name__ == '__main__':
    main()
