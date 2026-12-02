# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Serves the LoKI batch page (:data:`.app.LOKI`) on a new folder into which the runs
of :mod:`ess.batch.demo_experiment` arrive over time, as if the instrument wrote
them.

It needs the extra ``[loki-app]`` and esssans' test data, which ``ess.loki.data``
downloads at the first start.
``python -m ess.instruments.loki.arrivals --help`` lists the options.

The I(Q) workflow is real. Every run is a copy of one raw file of LoKI with all
nine banks, whose counts are noise, with the events of some of its pulses only and
its own run number (:func:`.copies.copy_run`). So the I(Q) of each sample minus
its can is not 0. The masks, the empty-beam run and the beam centre are made up
here. The page lists the first batches of a local workspace of :data:`.app.LOKI`:
"I(Q)", of each sample run and can run, and "Subtracted", of each sample run minus
its can. The detector and the masks are records that no batch lists.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import sys
import tempfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import scipp as sc
from ess.batch import (
    CorrectedFiles,
    FolderDefinitions,
    Header,
    WorkspaceHeader,
    file_sources,
    open_workspace,
    write_workspace_header,
)
from ess.batch.demo_experiment import (
    AT_START,
    FIRST_RUN,
    SAMPLES,
    Run,
    measurements,
)
from ess.batch.web import Pages, pages_of
from ess.batch.web.api import STATIC, create_app, every
from ess.loki import data
from ess.reduce.masking import write_pixel_masks

from ess.apps import Client, Status, file
from ess.apps.folder import write_files_table
from ess.spec import FileRef

from .app import LOKI
from .copies import copy_run
from .specs import BANKS, CALIBRATED_DETECTOR, IOFQ, MASKS

PULSES = 5
"""The pulses of the raw file."""

EMPTY_BEAM_RUN = FIRST_RUN - 1
"""The run number of the empty beam, which precedes the experiment."""

BEAM_CENTRE = {'x': 0.0, 'y': 0.0, 'z': 5.0}
"""On the axis, at the rear bank: the counts are noise and show no beam."""


def pulses(run: Run) -> int:
    """
    The pulses of the raw file whose events the copy of ``run`` holds.

    None for a run without events. One for a can, fewer than any sample, so
    that a sample minus its can is not 0. From 2 to 5 for a sample, by run
    number, so that samples differ. Every pulse for a transmission run.
    """
    if run.content.get('events') == 0:
        return 0
    if run.role == 'background':
        return 1
    if run.role == 'sample':
        return 2 + run.number % 4
    return PULSES


class Instrument:
    """
    Writes runs into ``directory`` and lists each in its ``files.csv``.

    It starts with the mask file and the empty-beam run.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.rows: list[dict[str, Any]] = []
        self._coda = Path(data.loki_coda_file())
        (directory / 'raw').mkdir(parents=True)
        (directory / 'calibration').mkdir()
        self.mask = directory / 'calibration' / 'beamstop.nxs'
        tube = sc.arange('tube', 56)
        write_pixel_masks(
            self.mask,
            {'loki_detector_0': {'beamstop': (tube >= 24) & (tube < 32)}},
            instrument='LOKI',
        )
        self.rows.append({'file': 'calibration/beamstop.nxs', 'kind': 'mask'})
        name = self._copy(EMPTY_BEAM_RUN, PULSES)
        self.empty_beam = FileRef(file=f'path:{name}')
        self.rows.append({'file': name, 'run': EMPTY_BEAM_RUN, 'kind': 'raw'})
        write_files_table(directory, self.rows)

    def measure(self, runs: Sequence[Run]) -> None:
        """Writes a copy of each of ``runs`` and lists it."""
        for run in runs:
            self.rows.append(
                {
                    'file': self._copy(run.number, pulses(run)),
                    'run': run.number,
                    'kind': 'raw',
                    'role': run.role,
                    'sample': run.sample,
                    'can': run.can,
                }
            )
        write_files_table(self.directory, self.rows)

    def _copy(self, run: int, pulses: int) -> str:
        """Writes a copy of the raw file as ``run``; returns its path in the folder."""
        name = f'raw/{run}.nxs'
        copy_run(self._coda, self.directory / name, pulses=pulses, run=str(run))
        return name


def pages(
    client: Client,
    files: CorrectedFiles,
    definitions: FolderDefinitions,
    header: WorkspaceHeader,
    instrument: Instrument,
    *,
    banks: Sequence[str] = BANKS,
    interval: float = 5.0,
    follow: bool = False,
) -> Pages:
    """
    Returns the batch pages of :data:`.app.LOKI`, with I(Q) over ``banks``.

    Reduces and persists the detector and its masks first, for the settings of
    I(Q) to refer to.

    Parameters
    ----------
    interval:
        The seconds between two steps of Follow.
    follow:
        Whether the batches "I(Q)" and "Subtracted" follow.
    """
    first = [dataclasses.replace(b, follow=follow) for b in LOKI.first['local']]
    return pages_of(
        dataclasses.replace(LOKI, first={'local': first}),
        client,
        files,
        definitions,
        header,
        interval=interval,
        settings={IOFQ.name: _settings(client, instrument, banks)},
    )


def _settings(
    client: Client, instrument: Instrument, banks: Sequence[str]
) -> dict[str, Any]:
    """The settings of I(Q), with the masks reduced."""
    detector = client.submit(
        CALIBRATED_DETECTOR, params={'run': instrument.empty_beam}, persist=True
    )
    masks = client.submit(
        MASKS,
        params={
            'detector': detector.ref('detector'),
            'mask_files': [file(path=instrument.mask)],
        },
        label='masks',
        persist=True,
    )
    reduced = [detector, masks]
    if set(client.wait(reduced)) != {Status.COMPLETED}:
        raise RuntimeError(f'detector and masks: {client.failure(reduced)}')
    return {
        'empty_beam': instrument.empty_beam,
        'direct_beam': None,
        'masks': masks.ref('masks'),
        'beam_centre': BEAM_CENTRE,
        # The monitors of the raw file count nothing outside 3-10 Å.
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 1.0, 'num_bins': 100},
        'banks': list(banks),
    }


def _say(text: str) -> None:
    sys.stdout.write(f'{datetime.now().astimezone():%H:%M:%S}  {text}\n')
    sys.stdout.flush()


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(
        description='Serve the LoKI batch page on a folder into which runs arrive.'
    )
    parser.add_argument('folder', type=Path, nargs='?', help='a new or empty folder')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument(
        '--arrive', type=float, metavar='SECONDS', help='a sample every SECONDS'
    )
    parser.add_argument(
        '--samples',
        type=int,
        default=len(SAMPLES),
        metavar='N',
        help=f'the samples ({len(SAMPLES)})',
    )
    parser.add_argument(
        '--start',
        type=int,
        metavar='M',
        help=f'with --arrive: the samples there at the start ({AT_START})',
    )
    parser.add_argument(
        '--follow',
        type=float,
        nargs='?',
        const=5.0,
        metavar='SECONDS',
        help='make the batches follow the files, a step every SECONDS (5)',
    )
    args = parser.parse_args()
    if args.start is not None and args.arrive is None:
        parser.error('--start goes with --arrive')
    if not (STATIC / 'vendor').is_dir():
        parser.exit(1, f'The page needs its libraries: sh {STATIC / "vendor.sh"}\n')
    directory = args.folder or Path(tempfile.mkdtemp(prefix='loki-arrivals-'))
    if directory.exists() and any(directory.iterdir()):
        parser.exit(1, f'{directory} is not empty\n')
    instrument = Instrument(directory)
    header = WorkspaceHeader(Header(directory.name))
    write_workspace_header(directory, header)
    client, files, definitions = open_workspace(
        directory, header, LOKI.bindings, allowed=file_sources(['local'])
    )
    _say(f'folder {directory}; reducing the detector and the masks')
    with client:

        def arrive(group: list[Run]) -> None:
            instrument.measure(group)
            for run in group:
                _say(f'arrived run {run.number}: {run.role} run of {run.sample!r}')

        groups = measurements(args.samples)
        # The first group holds a can and no sample.
        start = len(groups)
        if args.arrive is not None:
            start = 1 + (AT_START if args.start is None else args.start)
        for group in groups[:start]:
            arrive(group)
        made = pages(
            client,
            files,
            definitions,
            header,
            instrument,
            interval=args.follow or 5.0,
            follow=args.follow is not None,
        )

        later = [functools.partial(arrive, g) for g in groups[start:]]
        _say(f'serving http://localhost:{args.port}/; Ctrl-C stops')
        with every(args.arrive or 0, later):
            uvicorn.run(
                create_app(made), host='localhost', port=args.port, log_level='warning'
            )


if __name__ == '__main__':
    main()
