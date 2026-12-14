# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The batch page on fake SANS-shaped runs and a fake I(Q) reduction, for
working on the page. ``python -m ess.batch.web.demo --help`` lists the options.

A local workspace opened with no batch gets a chain of three batches, the
pattern of ADR 0016: "Runs", a row per run, which follows; "I(Q)" of every
sample run and can run, whose row source reads "Runs"; and "Subtracted" of
every sample run minus its can, whose row source reads "Runs" and "I(Q)".
With ``--arrive``, all three follow.

The runs are those of :mod:`ess.batch.demo_experiment`, each a JSON file of its
:attr:`~ess.batch.demo_experiment.Run.content`. The fake I(Q) of a run is its
:func:`~ess.batch.demo_experiment.scattering` with Poisson noise, so a
subtracted curve is close to the scattering of the particles alone. A run
without events fails, and a reduction of I(Q) takes 0.3 to 1 s.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import importlib.util
import json
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

import numpy as np
import pandas as pd
import scipp as sc
from pydantic import BaseModel, Field

from ess.apps import Client
from ess.apps.folder import write_files_table
from ess.apps.plotting import Curve, Curves, View
from ess.apps.testing import StagedFunction, read_file
from ess.spec import (
    Referenced,
    RunFile,
    TransmissionRunFile,
    WorkflowSpec,
    function_binding,
)

from .. import (
    App,
    FilesTable,
    FirstBatch,
    FolderDefinitions,
    Header,
    RowSource,
    WorkspaceHeader,
    file_sources,
    open_workspace,
    read_workspace_header,
    write_workspace_header,
)
from ..demo_experiment import AT_START, SAMPLES, Run, measurements, scattering
from ..export import exports_root
from ..table import KEY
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


class SubtractedIofQ(BaseModel, arbitrary_types_allowed=True):
    """I(Q) of a sample run minus that of its can, with the run numbers of both."""

    intensity: sc.DataArray
    run: str
    background_run: str


class SubtractOutputs(BaseModel):
    iofq: SubtractedIofQ = Field(title='I(Q)')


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
    version=2,
    title='Subtract the can',
    description='The I(Q) of a sample minus the I(Q) of its can, two records of '
    'demo-iofq.',
    params=SubtractParams,
    outputs=SubtractOutputs,
)


Role = Literal['sample', 'transmission', 'background']


class RunParams(BaseModel):
    run: RunFile = Field(title='Run')


class RunSummary(BaseModel, arbitrary_types_allowed=True):
    """The neutrons counted in a run, by wavelength."""

    counts: sc.DataArray


class RunOutputs(BaseModel):
    summary: RunSummary = Field(title='Run summary')


RUN_SUMMARY = WorkflowSpec(
    name='demo-run',
    version=1,
    title='Run summary',
    description='The neutrons counted in one run, by wavelength, read from its '
    'file at once.',
    params=RunParams,
    outputs=RunOutputs,
)

_WAVELENGTH = np.linspace(2.0, 12.0, 41)
"""The edges of the wavelength bins of a run summary, in Å."""
_DIRECT_BEAM = 100_000
"""The neutrons of the direct beam in a transmission run, before the sample."""


def _summarize(params: RunParams) -> RunOutputs:
    run = read_file(params.run)
    centres = (_WAVELENGTH[:-1] + _WAVELENGTH[1:]) / 2
    spectrum = np.exp(-(((centres - 4.5) / 2.5) ** 2))
    spectrum /= spectrum.sum()
    if 'transmission' in run:
        counted = _DIRECT_BEAM * run['transmission']
    else:
        counted = run['events']
    counts = sc.DataArray(
        sc.array(dims=['wavelength'], values=counted * spectrum, unit='counts'),
        coords={
            'wavelength': sc.array(
                dims=['wavelength'], values=_WAVELENGTH, unit='angstrom'
            )
        },
    )
    return RunOutputs(summary=RunSummary(counts=counts))


def _edges(binning: LinearQ | LogQ) -> np.ndarray:
    if isinstance(binning, LinearQ):
        return np.linspace(binning.q_min, binning.q_max, binning.bins + 1)
    decades = np.log10(binning.q_max / binning.q_min)
    n = max(2, round(decades * binning.per_decade))
    return np.geomspace(binning.q_min, binning.q_max, n + 1)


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


def _subtract(params: SubtractParams) -> SubtractOutputs:
    sample, can = params.sample, params.background
    return SubtractOutputs(
        iofq=SubtractedIofQ(
            intensity=sample.intensity - can.intensity,
            run=sample.run,
            background_run=can.run,
        )
    )


class RunFills(BaseModel):
    run: RunFile


class RunNotes(BaseModel):
    role: Role | None = None
    sample: str | None = Field(default=None, title='Sample name')
    can: str | None = Field(
        default=None,
        title='Can run',
        description='For a sample run: the run number of the can to subtract.',
    )


class MeasuredReads(BaseModel):
    run: RunFile
    role: Role | None
    sample: str | None


class MeasuredFills(BaseModel):
    run: RunFile
    transmission: TransmissionRunFile


class MeasuredNotes(BaseModel):
    name: str | None
    role: Literal['sample', 'background']


class SubtractedFills(BaseModel):
    sample: Referenced[IofQ]
    background: Referenced[IofQ]


class SubtractedNotes(BaseModel):
    name: str
    can: str | None


class SamplesRead(BaseModel):
    role: Role | None
    sample: str | None
    can: str | None


class IofQRead(BaseModel):
    iofq: Referenced[IofQ]


def _text(value: object) -> str | None:
    """``value`` as text, ``None`` if it is empty."""
    return None if pd.isna(value) or value == '' else str(value)


def per_run(files: pd.DataFrame) -> pd.DataFrame:
    """
    A row per run, keyed by its run number, with its file. Its role, its
    sample and its can, from the metadata of the file, are notes.
    """
    notes = {name: files[name].map(_text) for name in ('role', 'sample', 'can')}
    rows = pd.DataFrame({'run': files.index, **notes})
    return rows.set_axis(pd.Index(files['run'].map(str), name=KEY))


def pair_by_sample(runs: pd.DataFrame) -> pd.DataFrame:
    """
    A row per sample run and can run of ``runs``, the rows of the batch of the
    runs, with the transmission run of the same sample or can. The name and
    the role are notes.
    """
    role = runs['role'].fillna('')
    transmissions = runs[role == 'transmission']
    transmission = dict(zip(transmissions['sample'], transmissions['run'], strict=True))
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
    A row per sample run of ``runs`` whose I(Q) is in ``iofq``, the rows of a
    batch of I(Q), with its I(Q) and that of the can that its cell ``can``
    names by run number. The name and the can are notes.

    ``background`` is empty while the can has no I(Q) in ``iofq``.
    """
    found = iofq['iofq'].dropna().to_dict()
    role = runs['role'].fillna('')
    samples = runs[(role == 'sample') & runs.index.isin(list(found))]
    can = samples['can'].map(_text)
    return pd.DataFrame(
        {
            'name': samples['sample'],
            'can': can,
            'sample': samples.index.map(found),
            'background': can.map(found),
        },
        index=samples.index,
    )


def _iofq(outputs: IofQOutputs | SubtractOutputs) -> Curve:
    return Curve(outputs.iofq.intensity, quantity='I(Q)', xscale='log', yscale='log')


def _sample_and_can(
    outputs: SubtractOutputs, *, sample: IofQ, background: IofQ
) -> Curves:
    """The I(Q) of the sample, of the can, and of the sample minus the can."""
    return Curves(
        {
            'Sample': sample.intensity,
            'Can': background.intensity,
            'Sample minus can': outputs.iofq.intensity,
        },
        quantity='I(Q)',
        xscale='log',
        yscale='log',
    )


def _counts(outputs: RunOutputs) -> Curve:
    return Curve(outputs.summary.counts, quantity='Counts')


def run_range(table: pd.DataFrame) -> str:
    """
    The first and the last run of ``table``, a batch table keyed by run
    number, such as ``'runs 1\N{EN DASH}12'``. Keys that are no run number
    are left out.
    """
    runs = sorted(int(key) for key in table.index if key.isdigit())
    if not runs:
        return 'no runs'
    return (
        f'run {runs[0]}' if len(runs) == 1 else f'runs {runs[0]}\N{EN DASH}{runs[-1]}'
    )


_IOFQ = View(title='I(Q)', function=_iofq, returns=Curve)

DEMO_APP = App(
    title=IOFQ.title,
    bindings=[
        function_binding(RUN_SUMMARY, _summarize),
        StagedFunction(IOFQ, _reduce),
        function_binding(SUBTRACT, _subtract),
    ],
    sources={
        'runs': RowSource(
            per_run,
            fills=RunFills,
            notes=RunNotes,
            reads={'files': FilesTable(metadata=('run', 'role', 'sample', 'can'))},
            description='A row per run, keyed by its run number. Its role, '
            'sample and can are taken from the metadata of its file when the '
            'row is added.',
        ),
        'measured-runs': RowSource(
            pair_by_sample,
            fills=MeasuredFills,
            notes=MeasuredNotes,
            reads={'runs': MeasuredReads},
        ),
        'subtracted': RowSource(
            subtracted,
            fills=SubtractedFills,
            notes=SubtractedNotes,
            reads={'runs': SamplesRead, 'iofq': IofQRead},
        ),
    },
    staged={IOFQ.name},
    first={
        'local': [
            FirstBatch(source='runs', spec=RUN_SUMMARY, title='Runs', follow=True),
            FirstBatch(
                source='measured-runs',
                spec=IOFQ,
                title='I(Q)',
                parameter_columns=['thickness'],
                reads={'runs': 'Runs'},
            ),
            FirstBatch(
                source='subtracted',
                spec=SUBTRACT,
                title='Subtracted',
                reads={'runs': 'Runs', 'iofq': 'I(Q)'},
            ),
        ]
    },
    views={
        RUN_SUMMARY.name: [View(title='Counts', function=_counts, returns=Curve)],
        IOFQ.name: [_IOFQ],
        SUBTRACT.name: [
            _IOFQ,
            View(
                title='Sample and can',
                function=_sample_and_can,
                returns=Curves,
                inputs=('sample', 'background'),
            ),
        ],
    },
    summaries={RUN_SUMMARY.name: run_range, IOFQ.name: run_range},
)
"""
The demo. A workspace opened with no batch gets the batch "Runs" of every run,
which follows; the batch "I(Q)" of the sample and can runs with a
transmission run, with a column of thickness; and the batch "Subtracted". A
result of "Subtracted" has a second view, of the sample, the can and their
difference, which draws one row at a time. The header summarizes a batch of
runs or of I(Q) by its run range, and a batch of "Subtracted" by the statuses
of its rows.
"""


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
    directory: Path,
    *,
    samples: int = len(SAMPLES),
    catalogue: Callable[[str], Catalogue] | None = None,
) -> tuple[Client, FolderDefinitions, WorkspaceHeader]:
    """
    A client of the demo's workspace in ``directory``, the folder's
    definitions, and its header. A folder without ``files.csv`` gets
    the runs of ``samples`` samples, and one without ``workspace.json`` a local
    workspace of the proposal ``local``. The exports go to the catalogue of
    ``catalogue``, and to files under ``directory / 'exports'``.
    """
    if not (directory / 'files.csv').exists():
        runs = [run for group in measurements(samples) for run in group]
        measure(directory, runs)
    if not (directory / WORKSPACE_FILE).exists():
        write_workspace_header(directory, WorkspaceHeader(Header('Demo')))
    header = read_workspace_header(directory)
    opened = open_workspace(
        directory,
        header,
        DEMO_APP.bind(exports=exports_root(directory), catalogue=catalogue),
        allowed=file_sources(['local']),
    )
    return *opened, header


def fake_catalogue(proposal: str) -> Catalogue:
    """
    A SciCat in memory, from scitacean's fakes, with ``proposal`` and its
    principal investigator. It forgets the exported datasets at a restart.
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
        '--no-catalogue',
        action='store_true',
        help='offer no export to SciCat; else the demo exports to a SciCat in '
        'memory if the extra scicat is installed',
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
    # One fake SciCat per proposal, which the page and the exports share.
    catalogue = None
    if not args.no_catalogue and importlib.util.find_spec('scitacean') is not None:
        catalogue = functools.cache(fake_catalogue)
    try:
        client, definitions, header = open_demo(
            directory, samples=args.samples, catalogue=catalogue
        )
    except ValueError as error:  # such as definitions of another format
        raise SystemExit(str(error)) from None
    with client, every(args.arrive or 0, plan):
        pages = pages_of(
            app,
            client,
            definitions,
            header,
            interval=args.interval,
            catalogue=catalogue,
            exports=exports_root(directory),
        )
        serve(create_app(pages), port=args.port)


if __name__ == '__main__':
    main()
