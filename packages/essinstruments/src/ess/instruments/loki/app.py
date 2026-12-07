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

``essbatch`` makes the same batches on the workspace, and a beam centre for I(Q)
to use. With runs of the folder, write two templates::

    # centre.yaml
    spec: {name: loki-beam-centre, version: 3}
    params: {run: 70001}

    # iofq.yaml
    spec: {name: loki-iofq, version: 6}
    params:
      empty_beam: 70003
      direct_beam: null
      wavelength: {start: 3.0, stop: 10.0, num_bins: 35}
      q: {start: 0.01, stop: 1.0, num_bins: 100}

I(Q) reads the beam centre by the record that ``--print-record`` writes and
``--set`` passes on (``essbatch --help``)::

    set -e
    B="essbatch -w ROOT/NAME -a ess.instruments.loki.app:LOKI"
    CENTRE=$($B reduce centre.yaml -l centre --remaining --print-record)
    $B reduce iofq.yaml -l iofq --source measured-runs \\
        --set beam_centre=$CENTRE.centre
    echo 'spec: {name: loki-subtract, version: 2}' > subtract.yaml
    $B reduce subtract.yaml -l subtracted --source subtracted --upstream iofq

The first step changes nothing when run again. The last two make the batches, so
run them once; later, ``reduce -l iofq --set beam_centre=$CENTRE.centre
--remaining --settings-changed`` gives I(Q) a new beam centre.

``essbatch reduce`` persists the outputs, so the page then offers the beam centre
under "Beam centre", "From a result". The page lists the batches centre, iofq and
subtracted, so it makes no batch when it opens the workspace. The tab Result of the
batch centre shows the rear bank with a cross at the centre.

No pixel is masked: no spec accepts masks.

With ``wavelength_bands: 4`` in the params of ``iofq.yaml``, each row also gets
I(Q) in four wavelength bands, which the tab Result shows as "I(Q) by band", a
curve per band. The curves of a sample that scatters elastically overlap; where
they do not, check the corrections. The bands are not subtracted and not written
to the NXcanSAS file.
"""

from typing import Literal

from ess.batch import App, FirstBatch
from pydantic import BaseModel, Field

from .batch import SOURCES, STAGED
from .bindings import BINDINGS
from .specs import BANK_HISTOGRAM, IOFQ, SUBTRACT
from .views import VIEWS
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
    views=VIEWS,
    writers=WRITERS,
    description_templates={SUBTRACT.name: 'Sample {key}, can subtracted {can}'},
)
