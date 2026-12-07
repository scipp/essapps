# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
LoKI's I(Q) as a batch application, :data:`LOKI`. It needs the extra
``[loki-app]``. The batch pages (:mod:`ess.batch.web`) serve it on the workspaces
of a root folder::

    python -m ess.batch.web ess.instruments.loki.app:LOKI ROOT [--port 8000]
        [--interval SECONDS] [--scicat PROFILE]... [--no-local]

``http://localhost:8000/`` lists the workspace folders in ``ROOT``
(:func:`ess.batch.workspaces`), makes a new one, and opens one at
``/workspaces/<name>/``. A workspace stays open until it is removed on that page
or the server stops. Before ``essbatch`` works on it, stop the server or close
the workspace (``POST api/workspaces/<name>/close``).

The proposal and the file source of a workspace are in its ``workspace.json``
(``packages/essbatch/docs/batch.md``, "Workspaces of a root folder"). By default
the server allows the file source ``local``: the ``files.csv`` of the folder lists
the run, role and sample of each file, and the can of each sample run, as
``essbatch files`` writes it from a run table with these columns. A workspace made
on the page lists no run until then::

    cd ROOT/NAME
    essbatch files ess.instruments.loki.files:read_metadata --with runs.xlsx \\
        -o files.csv

``--scicat staging.ess`` allows the file source ``scicat:staging.ess``: the raw
datasets of the proposal in that SciCat (:class:`~ess.apps.scicat.ScicatFiles`).
The server logs in to each profile at its start, as :mod:`.scicat` describes, and
does not log in again once the login expires. ``--no-local`` refuses local
workspaces, for a server that allows SciCat only. SciCat states no role, so the
Runs view shows the runs without one until a person sets it. A run is read from the
path SciCat states, such as ``/ess/raw/...``. So reducing works only where that path
is mounted.

A local workspace opened with no batch gets a chain of two batches:

- "I(Q)": a row per run of role sample or background, with the last transmission
  run of its sample (:func:`~.batch.pair_by_sample`).
- "Subtracted": a row per sample run whose I(Q) is done in "I(Q)", minus the I(Q)
  of its can (:func:`~.batch.subtracted`).

A workspace of SciCat opened with no batch gets a batch of the bank histogram
(:data:`~.specs.BANK_HISTOGRAM`), with a row per raw run. The tab "Output" writes
I(Q) as NXcanSAS (:mod:`.writers`), and any output as scipp HDF5. The description
of a result of "Subtracted" starts with ``Sample 70004, can subtracted 70001``: the
run of the sample and the run of its can.

The settings of I(Q) refer to the masks by a record. So reduce the detector and the
masks first, on the workspace, before the page opens it. With a run and a mask file
of the folder, write three templates::

    # detector.yaml
    spec: {name: loki-calibrated-detector, version: 2}
    params: {run: 70001}

    # masks.yaml
    spec: {name: loki-masks, version: 2}
    params:
      mask_files: [path:calibration/beamstop.nxs]

    # iofq.yaml
    spec: {name: loki-iofq, version: 5}
    params:
      empty_beam: 70003
      direct_beam: null
      beam_centre: {x: 0.0, y: 0.0, z: 5.0}
      wavelength: {start: 3.0, stop: 10.0, num_bins: 35}
      q: {start: 0.01, stop: 1.0, num_bins: 100}

The masks read the detector, and I(Q) the masks, by the record that
``--print-record`` writes and ``--set`` passes on (``essbatch --help``)::

    set -e
    B="essbatch -w ROOT/NAME -a ess.instruments.loki.app:LOKI"
    DETECTOR=$($B reduce detector.yaml -l detector --remaining --print-record)
    MASKS=$($B reduce masks.yaml -l masks --set detector=$DETECTOR.detector \\
        --remaining --print-record)
    $B reduce iofq.yaml -l iofq --source measured-runs --set masks=$MASKS.masks
    echo 'spec: {name: loki-subtract, version: 2}' > subtract.yaml
    $B reduce subtract.yaml -l subtracted --source subtracted --upstream iofq

The first two steps change nothing when run again. The last two make the batches,
so run them once; later, ``reduce -l iofq --set masks=$MASKS.masks --remaining
--settings-changed`` gives I(Q) new masks.

``essbatch reduce`` persists the outputs, so the page then offers the masks under
"Masks", "From a result". ``path:`` refers to a file by its path in the folder, as
``files.csv`` lists it. The page lists the batches detector, masks, iofq and
subtracted, so it makes no batch when it opens the workspace.

With ``wavelength_bands: 4`` in the params of ``iofq.yaml``, each row also gets
I(Q) in four wavelength bands, which the tab Result shows as "I(Q) by band", a
curve per band. The curves of a sample that scatters elastically overlap; where
they do not, check the corrections. The bands are not subtracted and not written
to the NXcanSAS file.
"""

from collections.abc import Mapping
from typing import Literal

import scipp as sc
from ess.batch import App, FirstBatch
from pydantic import BaseModel, Field

from ess.apps.plotting import Curve, Curves, Image, Images, Marker, View

from .batch import SOURCES, STAGED
from .bindings import BINDINGS
from .images import centre_bank, masked, on_detector
from .specs import (
    BANK_HISTOGRAM,
    BEAM_CENTRE,
    CALIBRATED_DETECTOR,
    CREATE_MASK,
    IOFQ,
    MASKS,
    SUBTRACT,
    BankHistogramOutputs,
    BeamCentreOutputs,
    CalibratedDetectorOutputs,
    DetectorImage,
    IofQOutputs,
    MasksOutputs,
    PixelMasks,
    SubtractOutputs,
)
from .writers import WRITERS


class Marks(BaseModel):
    """What a person may correct about a run in the Runs view."""

    role: Literal['sample', 'transmission', 'background', 'empty_beam'] | None = None
    sample: str | None = Field(default=None, title='Sample name')
    can: str | None = Field(
        default=None,
        title='Can run',
        description='For a sample run: the run number of the can to subtract.',
    )


def _iofq(outputs: IofQOutputs | SubtractOutputs) -> Curve:
    return Curve(outputs.iofq.intensity, quantity='I(Q)', xscale='log', yscale='log')


def _iofq_by_band(outputs: IofQOutputs) -> Curves:
    """I(Q) of each wavelength band, labelled by the wavelength range of the band."""
    bands = outputs.iofq_bands
    if bands is None:
        raise ValueError(
            'this I(Q) was reduced without wavelength bands; set wavelength_bands '
            'and reduce it again'
        )
    ranges = bands.coords['wavelength']
    return Curves(
        {
            f'{start:g}-{stop:g} {ranges.unit}': bands['band', i]
            for i, (start, stop) in enumerate(ranges.values)
        },
        quantity='I(Q)',
        xscale='log',
        yscale='log',
    )


def _transmission(outputs: IofQOutputs) -> Curve:
    return Curve(outputs.transmission_fraction, quantity='Transmission')


def _counts(outputs: BankHistogramOutputs) -> Curve:
    return Curve(outputs.histogram, quantity='Counts')


def _centre_on_image(
    outputs: BeamCentreOutputs, *, detector: DetectorImage, masks: PixelMasks
) -> Image:
    """The image of the bank that the centre was found from, and the centre."""
    centre = outputs.centre
    marker = Marker(
        sc.scalar(centre.x, unit='m'),
        sc.scalar(centre.y, unit='m'),
        label=f'Centre: x = {centre.x:.4f} m, y = {centre.y:.4f} m',
    )
    return Image(
        centre_bank(detector, masks), quantity='Counts', markers=[marker], scale='log'
    )


def _on_detector(banks: Mapping[str, sc.DataArray]) -> Images:
    """
    The counts of each bank on its own plane, labelled by bank. One image of all
    banks would mix banks at different distances from the sample.
    """
    return Images(
        {
            bank: Image(on_detector(counts), quantity='Counts', scale='log')
            for bank, counts in banks.items()
        }
    )


def _detector_image(outputs: CalibratedDetectorOutputs) -> Images:
    return _on_detector(outputs.detector.banks)


def _masks_on_image(outputs: MasksOutputs, *, detector: DetectorImage) -> Images:
    """The detector image without the masked pixels, which are left blank."""
    return _on_detector(masked(detector, outputs.masks))


_IOFQ = View(title='I(Q)', function=_iofq, returns=Curve)
_MASKS_ON_IMAGE = View(
    title='Masks on image',
    function=_masks_on_image,
    returns=Images,
    inputs=('detector',),
)

LOKI = App(
    title='LoKI I(Q)',
    bindings=BINDINGS,
    sources=SOURCES,
    staged=STAGED,
    first={
        'local': [
            FirstBatch(source='measured-runs', spec=IOFQ, title='I(Q)'),
            FirstBatch(source='subtracted', spec=SUBTRACT, title='Subtracted'),
        ],
        'scicat': [
            FirstBatch(source='raw-runs', spec=BANK_HISTOGRAM, title='Raw runs')
        ],
    },
    marks=Marks,
    views={
        CALIBRATED_DETECTOR.name: [
            View(title='Detector image', function=_detector_image, returns=Images)
        ],
        MASKS.name: [_MASKS_ON_IMAGE],
        CREATE_MASK.name: [_MASKS_ON_IMAGE],
        IOFQ.name: [
            _IOFQ,
            View(title='I(Q) by band', function=_iofq_by_band, returns=Curves),
            View(title='Transmission', function=_transmission, returns=Curve),
        ],
        SUBTRACT.name: [_IOFQ],
        BANK_HISTOGRAM.name: [View(title='Counts', function=_counts, returns=Curve)],
        BEAM_CENTRE.name: [
            View(
                title='Centre on image',
                function=_centre_on_image,
                returns=Image,
                inputs=('detector', 'masks'),
            )
        ],
    },
    writers=WRITERS,
    description_templates={SUBTRACT.name: 'Sample {key}, can subtracted {can}'},
)
