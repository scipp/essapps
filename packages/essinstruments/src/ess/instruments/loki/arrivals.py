# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Serves the LoKI batch page (:mod:`.web`) on a new folder into which runs arrive
over time, as if the instrument wrote them.

It needs the extra ``[loki-app]`` and esssans' test data, which ``ess.loki.data``
downloads at the first start.
``python -m ess.instruments.loki.arrivals --help`` lists the options.

The I(Q) workflow is real. Every run is a copy of one raw file of LoKI with all
nine banks, whose counts are noise, with the events of some of its pulses only and
its own run number (:func:`.copies.copy_run`). So the I(Q) of each sample minus
the can is not 0. The run numbers, sample names, roles, masks and beam centre are
made up here. The page lists two batches of I(Q): "Cans", whose one row is the can,
and "Sample runs", whose rows subtract it (:func:`pages`). The detector and the
masks are records that no batch lists.
"""

from __future__ import annotations

import argparse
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
    Intake,
    WorkspaceHeader,
    file_sources,
    left_to_reduce,
    open_workspace,
    write_workspace_header,
)
from ess.batch.web import Pages
from ess.batch.web.api import STATIC, create_app, every
from ess.loki import data
from ess.reduce.masking import write_pixel_masks

from ess.apps import Client, Status, file
from ess.apps.folder import write_files_table
from ess.spec import FileRef

from .bindings import BINDINGS
from .copies import copy_run
from .specs import BANKS, CALIBRATED_DETECTOR, MASKS
from .web import build

FIRST_RUN = 70001

EXPERIMENT = (
    ('AgBeh', 'sample', 5),
    ('AgBeh', 'transmission', 5),
    ('porous silica', 'sample', 4),
    ('porous silica', 'transmission', 5),
    ('ISIS polymer', 'sample', 3),
    ('ISIS polymer', 'transmission', 5),
    ('d-SDS', 'sample', 2),
    ('d-SDS', 'transmission', 5),
    ('water', 'sample', 5),
    ('water', 'transmission', 5),
    ('water', 'sample', 4),  # measured again: a second row
    ('water', 'transmission', 5),  # a newer transmission run
)
"""
The runs that arrive, in order, as ``(sample, role, pulses)``: the number of
pulses whose events the run holds, of the :data:`PULSES` of the raw file.

The last transmission run changes no row. The two rows of ``water`` retain the
transmission run they were added with.
"""

PULSES = 5
"""The pulses of the raw file."""

CAN_PULSES = 1
"""The pulses of the can, fewer than those of any sample."""

BEAM_CENTRE = {'x': 0.0, 'y': 0.0, 'z': 5.0}
"""On the axis, at the rear bank: the counts are noise and show no beam."""


def arrivals(count: int) -> list[tuple[str, str, int]]:
    """
    Returns the first ``count`` arrivals of :data:`EXPERIMENT`, repeated with
    numbered samples::

        arrivals(13)[-1]  # ('AgBeh #2', 'sample', 5)
    """
    plan = []
    for i in range(count):
        sample, role, pulses = EXPERIMENT[i % len(EXPERIMENT)]
        repeat = i // len(EXPERIMENT)
        plan.append((f'{sample} #{repeat + 1}' if repeat else sample, role, pulses))
    return plan


class Instrument:
    """
    Writes runs into ``directory`` and lists each in its ``files.csv``.

    It starts with the mask file, the can, the can's transmission run, and the
    empty-beam run.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.rows: list[dict[str, Any]] = []
        self.next_run = FIRST_RUN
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
        self.can = self.measure('background', 'empty can', CAN_PULSES)
        self.measure('transmission', 'empty can', PULSES)
        self.empty_beam = self.measure(None, None, PULSES)

    def measure(self, role: str | None, sample: str | None, pulses: int) -> FileRef:
        """Writes a run with the next number, of the events of ``pulses`` pulses."""
        run, self.next_run = self.next_run, self.next_run + 1
        name = f'raw/{run}.nxs'
        copy_run(self._coda, self.directory / name, pulses=pulses, run=str(run))
        self.rows.append(
            {'file': name, 'run': run, 'kind': 'raw', 'role': role, 'sample': sample}
        )
        write_files_table(self.directory, self.rows)
        return FileRef(file=f'path:{name}')


def pages(
    client: Client,
    files: CorrectedFiles,
    definitions: FolderDefinitions,
    instrument: Instrument,
    *,
    banks: Sequence[str] = BANKS,
    interval: float = 5.0,
    follow: bool = False,
) -> Pages:
    """
    Returns the batch pages of I(Q) over ``banks`` (:func:`.web.build`), with the
    can reduced and subtracted from the sample runs.

    Reduces and persists the detector and its masks, for the settings of I(Q) to
    refer to. Then reduces the one row of the batch "Cans", and sets the
    ``background`` of the batch "Sample runs" to its I(Q).

    Parameters
    ----------
    interval:
        The seconds between two steps of Follow.
    follow:
        Whether the batch "Sample runs" follows.
    """
    made = build(
        client,
        files,
        definitions,
        folder=instrument.directory.name,
        settings=_settings(client, instrument, banks),
        interval=interval,
        follow='sample-runs' if follow else None,
    )
    _subtract_can(made.intake)
    return made


def _settings(
    client: Client, instrument: Instrument, banks: Sequence[str]
) -> dict[str, Any]:
    """The settings of I(Q) other than ``background``, with the masks reduced."""
    detector = client.submit(
        CALIBRATED_DETECTOR, params={'run': instrument.can}, persist=True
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


def _subtract_can(intake: Intake) -> None:
    """
    Reduce the batch of the source ``can-runs``, and set the ``background`` of
    the batch of ``sample-runs`` to the I(Q) of its one row.
    """
    labels = {intake.row_source(label): label for label in intake.manager.headers()}
    cans = intake.manager.batch(labels['can-runs'])
    (can,) = cans.reduce(left_to_reduce(cans.state())).values()
    client = intake.manager.client
    if client.wait([can]) != [Status.COMPLETED]:
        raise RuntimeError(f'the can: {client.failure([can])}')
    samples = intake.manager.batch(labels['sample-runs'])
    samples.settings = {**samples.settings, 'background': can.ref('iofq')}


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
        '--arrive',
        type=float,
        default=15.0,
        metavar='SECONDS',
        help='a run every SECONDS',
    )
    parser.add_argument('--count', type=int, default=len(EXPERIMENT), help='runs')
    parser.add_argument(
        '--start', type=int, default=0, metavar='M', help='runs there at the start'
    )
    parser.add_argument(
        '--follow',
        type=float,
        nargs='?',
        const=5.0,
        metavar='SECONDS',
        help='make the batch "Sample runs" follow the files, a step every SECONDS (5)',
    )
    args = parser.parse_args()
    if not (STATIC / 'vendor').is_dir():
        parser.exit(1, f'The page needs its libraries: sh {STATIC / "vendor.sh"}\n')
    directory = args.folder or Path(tempfile.mkdtemp(prefix='loki-arrivals-'))
    if directory.exists() and any(directory.iterdir()):
        parser.exit(1, f'{directory} is not empty\n')
    instrument = Instrument(directory)
    header = WorkspaceHeader(Header(directory.name))
    write_workspace_header(directory, header)
    client, files, definitions = open_workspace(
        directory, header, BINDINGS, allowed=file_sources(['local'])
    )
    _say(f'folder {directory}; reducing the detector, the masks and the can')
    with client:

        def arrive(sample: str, role: str, pulses: int) -> None:
            ref = instrument.measure(role, sample, pulses)
            name = ref.file.removeprefix('path:')
            _say(f'arrived {name}: {role} run of {sample!r}, {pulses} pulses')

        plan = arrivals(args.count)
        for arrival in plan[: args.start]:
            arrive(*arrival)
        made = pages(
            client,
            files,
            definitions,
            instrument,
            interval=args.follow or 5.0,
            follow=args.follow is not None,
        )

        later = [functools.partial(arrive, *a) for a in plan[args.start :]]
        _say(f'serving http://localhost:{args.port}/; Ctrl-C stops')
        with every(args.arrive, later):
            uvicorn.run(
                create_app(made), host='localhost', port=args.port, log_level='warning'
            )


if __name__ == '__main__':
    main()
