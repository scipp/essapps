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
the run, role and sample of each file, the can of each sample run, and the
sequence of a run measured to be combined with others, as ``essbatch files``
writes it from a run table with these columns. A workspace made
on the page lists no run until then::

    cd ROOT/NAME
    essbatch files ess.instruments.loki.files:read_metadata --with runs.xlsx \\
        -o files.csv

``--scicat staging.ess`` allows the file source ``scicat:staging.ess``: the raw
datasets of the proposal in that SciCat (:class:`~ess.apps.scicat.ScicatFiles`).
The server logs in to each profile at its start, as :mod:`.scicat` describes, and
does not log in again once the login expires. ``--no-local`` refuses local
workspaces, for a server that allows SciCat only. A run is read from the path
SciCat states, such as ``/ess/raw/...``. So reducing works only where that path
is mounted.

Every workspace opened with no batch gets the batch "Runs" first, and it follows:
a row per raw run (:func:`~.batch.per_run`), with the run summary
(:data:`~.specs.RUN_SUMMARY`): what the file states about the run, such as its
start time and the temperature of the sample, and the events of each bank and
over the run. Its cells role, sample and can are taken from the metadata of the
file when the row is added. SciCat states no role and no can, and a sample only
for some datasets, so in a workspace of SciCat a person writes them into the
cells of "Runs". An edited cell reaches the rows that the other batches make
later, and no row that they have.

A local workspace also gets a chain of two batches:

- "I(Q)": a row per run of role sample or background in "Runs", with the last
  transmission run of its sample (:func:`~.batch.pair_by_sample`).
- "Subtracted": a row per sample run whose I(Q) is done in "I(Q)", minus the I(Q)
  of the can that its cell can in "Runs" holds (:func:`~.batch.subtracted`).

Runs measured to be combined are a sequence. The cell sequence of "Runs" holds
the run number of the first run of the sequence; a run with an empty cell is in
the sequence of its own run number. No file states it, so a person writes it
into "Runs", or into the run table of a local workspace. After looking at the
I(Q) of each run, a person sets its cell verdict in "I(Q)": good if nothing is
wrong with it, doubtful if it is usable depending on how strict one is, bad if
it is never to be combined. The source leaves the verdict empty, and replacing
a row keeps it.

"Combined I(Q)" (:data:`~.specs.COMBINED_IOFQ`) is not among the first
batches, since it needs the settings of "I(Q)" and the verdicts. On the page
of "I(Q)", "New batch" with the workflow Combined I(Q) and the rows of
``combined`` starts with the settings of "I(Q)". Per sequence, it has a row of
the good runs read as one run, and if some are doubtful, a row of the good and
doubtful runs (:func:`~.batch.combined`). A row is keyed by its runs, such as
``60337-60339+60341``, so another choice of runs is another row: after a
verdict changes, "Add rows" offers it, and the earlier rows keep their runs and
results until a person removes them. The batch does not follow, since nothing
tells when a sequence is complete. A batch of ``subtracted`` reads either batch
of I(Q) (:func:`~.batch.subtracted`); one that reads "Combined I(Q)" is made
with "New batch" too. The can of a row is the one can that the runs of its
sequence state, and both rows of a sample are subtracted from the row of the
good runs of the sequence of the can. If that sequence has several such rows,
after its verdicts changed, the background is empty until a person chooses it
or removes the rows of the can not wanted.

An export of I(Q) or of "Subtracted", made by "+ Export" or ``essbatch
export-batch``, writes NXcanSAS (:mod:`.writers`) or scipp HDF5, and so does the
download of results in the menu Files. The description of an export of
"Subtracted" starts with ``Sample 70004, can subtracted 70001``: the run of the
sample and the run of its can.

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

The batch of the runs comes first, since the other row sources read it.
``--upstream NAME=LABEL`` gives the batch that a source reads as ``NAME``
(``essbatch sources`` lists them). I(Q) reads the beam centre by the record that
``--print-record`` writes and ``--set`` passes on (``essbatch --help``)::

    set -e
    B="essbatch -w ROOT/NAME -a ess.instruments.loki.app:LOKI"
    echo 'spec: {name: loki-run-summary, version: 2}' > runs.yaml
    echo 'spec: {name: loki-subtract, version: 2}' > subtract.yaml
    $B reduce runs.yaml -l runs --source runs
    CENTRE=$($B reduce centre.yaml -l centre --remaining --print-record)
    $B reduce iofq.yaml -l iofq --source measured-runs --upstream runs=runs \\
        --set beam_centre=$CENTRE.centre
    $B reduce subtract.yaml -l subtracted --source subtracted \\
        --upstream runs=runs --upstream iofq=iofq

The step of the beam centre changes nothing when run again. The other three make
the batches, so run them once; later, ``reduce -l iofq --set
beam_centre=$CENTRE.centre --remaining --settings-changed`` gives I(Q) a new beam
centre. For the runs that arrive later, let the three batches follow::

    $B follow -l runs --steps 1
    $B follow -l iofq --steps 1
    $B follow -l subtracted

A person writes a role, a sample, a can or a sequence into the batch of the
runs::

    $B show -l runs -o runs.csv   # edit the column role, sample, can or sequence
    $B reduce runs.yaml runs.csv -l runs --remaining

The verdicts go into I(Q) the same way, with the settings of the batch as the
template. Then the batch of combined I(Q) starts from these settings, with the
spec in ``combined.yaml`` changed to ``{name: loki-iofq-combined, version:
1}``, and a batch of ``subtracted`` reads it::

    $B show -l iofq -o iofq.csv   # write good, doubtful or bad into verdict
    $B template -l iofq -o now.yaml
    $B reduce now.yaml iofq.csv -l iofq --remaining
    $B template -l iofq -o combined.yaml   # then change its spec
    $B reduce combined.yaml -l combined --source combined \\
        --upstream runs=runs --upstream iofq=iofq
    $B reduce subtract.yaml -l subtracted-combined --source subtracted \\
        --upstream runs=runs --upstream iofq=combined

After a verdict changes, ``$B available -l combined`` lists the new choices of
runs, and ``$B add -l combined KEY...`` adds them. If a doubtful run is judged good,
a row of the same runs gets another selection: ``available --changed`` lists it,
and ``add --replace`` takes it.

``essbatch reduce`` persists the outputs, so the page then offers the beam centre
under "Beam centre", "From a result". The page lists the batches runs, centre,
iofq and subtracted, so it makes no batch when it opens the workspace. The tab
Result of the batch centre shows the rear bank with a cross at the centre.

No pixel is masked: no spec accepts masks.

With ``wavelength_bands: 4`` in the params of ``iofq.yaml``, each row also gets
I(Q) in four wavelength bands, which the tab Result shows as "I(Q) by band", a
curve per band. The curves of a sample that scatters elastically overlap; where
they do not, check the corrections. The bands are not subtracted and not written
to the NXcanSAS file.
"""

from ess.batch import App, FirstBatch

from .batch import SOURCES, STAGED, run_range
from .bindings import BINDINGS
from .specs import IOFQ, RUN_SUMMARY, SUBTRACT
from .views import VIEWS
from .writers import WRITERS

_RUNS = FirstBatch(source='runs', spec=RUN_SUMMARY, title='Runs', follow=True)

LOKI = App(
    title='LoKI I(Q)',
    bindings=BINDINGS,
    sources=SOURCES,
    staged=STAGED,
    first={
        'local': [
            _RUNS,
            FirstBatch(
                source='measured-runs', spec=IOFQ, title='I(Q)', reads={'runs': 'Runs'}
            ),
            FirstBatch(
                source='subtracted',
                spec=SUBTRACT,
                title='Subtracted',
                reads={'runs': 'Runs', 'iofq': 'I(Q)'},
            ),
        ],
        'scicat': [_RUNS],
    },
    views=VIEWS,
    writers=WRITERS,
    description_templates={SUBTRACT.name: 'Sample {key}, can subtracted {can}'},
    summaries={binding.spec.name: run_range for binding in BINDINGS},
)
