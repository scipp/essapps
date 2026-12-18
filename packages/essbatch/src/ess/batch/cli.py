# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The command ``essbatch``: an application of the batch layer, as the page is.
Its help, :data:`_HELP` and the description of each command, is the
documentation for a person who operates batches (ADR 0014).

A command is a function of :class:`_Context` that returns a :data:`_Result`, and
an item of :data:`_COMMANDS` that names it with its arguments and checks.
The commands are thin: the rules are those of ``BatchManager``, ``Intake``
and ``Batch``, as the page applies them, so a label is one batch whoever
works on it.

One process works on a folder at a time: a command that opens the folder
fails on one that another process holds. ``files`` does not open the folder,
so it runs while ``follow`` holds it. The loop of ``follow`` ends at the
first SIGINT, SIGTERM or SIGHUP, or after ``--steps``, once the reductions
that run have ended; a second signal ends the process at once
(:func:`_stopped_by_signals`).
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import signal
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
import yaml

from ess.apps.client import Client
from ess.apps.errors import Stopped, SubmitError, error_text
from ess.apps.files import replace_at_once
from ess.apps.folder import described, folder_files, scan_folder
from ess.apps.log import Log, Opened, Submitted
from ess.apps.records import Record, SpecId, Status, Template
from ess.spec import WorkflowSpec, dot

from . import frames
from .app import App, Bound, imported, imported_app
from .auto import Step
from .definition import DefinitionWriteError, FolderDefinitions, Header, template_of
from .export import (
    EXPORT_METHODS,
    by_writer,
    create_export,
    export_method,
    export_refusal,
    export_spec_name,
    export_table,
    exports_root,
    is_export_spec,
    not_cleared,
)
from .intake import Intake, not_registered, step_failure
from .manager import BatchManager
from .reduction import Batch
from .source import FilesTable, Range, RowSource, columns_read, outputs_read
from .table import KEY, SUFFIXES, plain_outputs, read_table, read_text, write_table
from .templates import checked_settings, load_template, settings_text, template_to_fill
from .workflow_map import Giver, Unmet, WorkflowMap, workspace_map
from .workspaces import (
    WORKSPACE_FILE,
    WorkspaceHeader,
    file_sources,
    open_workspace,
    read_workspace_header,
    write_workspace_header,
)

if TYPE_CHECKING:
    from ess.apps.scicat import Catalogue


_HELP = """Reduce many runs as batches, on a workspace folder.

A batch is a template and a batch table, stored in the folder under a label.
Each row of the batch table is one reduction, such as of one sample run. The
template holds the settings that the rows share.

The options before the command give the folder and the application
(ess.batch.App): the reductions that the folder runs, the row sources (which
make rows from the files and from batches) and the file formats of the results
besides scipp HDF5. An export to SciCat also needs the catalogue (-c), a
function from the proposal of the folder to the catalogue, which needs the
extra scicat:

    B="essbatch -w FOLDER -a package.module:APP"

A first session, in this order. Each command has its own --help:

    cd FOLDER; essbatch files package.module:read --with runs.xlsx -o files.csv
                                  # the files of the folder; --with adds the role
                                  # and sample of each run from a run table
    essbatch -c package.module:CATALOGUE files --proposal P -o files.csv
                                  # or the raw files of proposal P in SciCat;
                                  # files writes workspace.json if missing
    $B specs                      # the reductions: name, version, title, outputs
    $B map                        # the reductions in the order to run them: what
                                  # fills each parameter, and what is missing
    $B template SPEC -o t.yaml    # a template of SPEC: what each parameter accepts
    $B sources                    # the row sources: what each fills, and how
    $B rows SOURCE                # the rows that SOURCE makes now; KEY is column 1
    $B reduce t.yaml --source SOURCE -l water --first KEY
                                  # make the batch water of the rows there are now,
                                  # from the row KEY on (or --last KEY, or all), and
                                  # reduce them; --later: none now; it does not follow
    $B reduce t.yaml runs.csv -l water   # or of a table file of your own
    $B reduce runs.csv -l water   # a new table file for water, with its settings
    $B batches                    # the batches, with how many rows are reduced
    $B show -l water              # the batch table of water, with each row's status
    $B reduce -l water --remaining       # reduce the rows that are not done
    $B reduce -l water --set NAME=VALUE --remaining --settings-changed
                                  # change a setting, and reduce the rows again
    $B template -l water -o now.yaml     # the settings of water, as a template
    $B export -l water results    # write the results of the rows of water
    $B export-batch -l water --to files
                                  # make the export batch water-files of water,
                                  # and export each row to the exports folder
    $B -c package.module:CATALOGUE export-batch -l water --to catalogue
                                  # or to SciCat, a dataset per row, once
    $B available -l water         # the rows of the row source that water lacks
    $B add -l water KEY...        # add those rows to water; reduces nothing
    $B available -l water --changed      # the rows of water that the source
                                  # now makes with other cells
    $B add -l water --replace KEY...     # take those rows as the source makes
                                  # them now; reduce --remaining reduces them
    $B follow -l water --steps 3  # add and reduce the rows that arrive: 3 steps,
                                  # or until Ctrl-C without --steps
    $B follow                     # go on with every batch that follows
    $B stop -l water              # water follows no more; --all: no batch
    $B clear -l water             # delete the stored results of water, to free
                                  # disk; reduce -l water --remaining computes them
                                  # again; --all: of every record of the folder
    $B remove -l water            # remove the batch; its records stay; --clear:
                                  # clear its results first

A template is YAML: the spec, and a value for each parameter that the rows
share. A parameter that each row gives in its own column of the batch table (a
parameter column) may be left out; a value given for it is used by the rows
whose cell is empty:

    spec: {name: loki-beam-centre, version: 3}
    params:
      run: path:raw/70001.nxs

Here run is a file, by its path in files.csv. The template that
"template SPEC" writes explains how to write each kind of value.

A setting may be a result of another batch, such as the beam centre that
I(Q) reads. Reduce that batch first, and pass its result with --set as
RECORD.OUTPUT, the output OUTPUT of the record RECORD. --print-record writes
the record of the one row of the batch to stdout if the row is done; else it
writes nothing and exits with 3. With --remaining on each step, a second run
of the script changes nothing:

    set -e
    CENTRE=$($B reduce centre.yaml -l centre --remaining --print-record)
    $B reduce iofq.yaml -l iofq --set beam_centre=$CENTRE.centre --remaining

After a new result of the beam centre, NEW, pass it to I(Q):

    $B reduce -l iofq --set beam_centre=$NEW.centre --remaining --settings-changed

A row may read a result of another batch, such as the I(Q) of a sample run
and of its can. The column reads of sources lists the tables that a row source
makes its rows from, each as NAME: the files table, or a batch, with the
columns and outputs read of it. --upstream NAME=LABEL chooses the batch read
as NAME when the batch is made, once per batch that the source reads. The
description of the source states when a row is complete, such as once the
I(Q) of the sample run and of its can are done:

    $B reduce runs.yaml --source runs -l runs
    $B reduce iofq.yaml --source measured-runs --upstream runs=runs -l iofq
    $B rows subtracted --upstream runs=runs --upstream iofq=iofq
                                  # the rows that subtracted makes now
    $B reduce subtract.yaml --source subtracted --upstream runs=runs \\
        --upstream iofq=iofq -l subtract
    $B follow -l runs --steps 1   # runs follows
    $B follow -l iofq --steps 1   # iofq follows too
    $B follow -l subtract         # and subtract: each step steps runs, then
                                  # iofq, then subtract, which reads both

A row keeps the records it was added with. After a new can is written into
the batch runs, or an I(Q) is reduced again (show lists it in the column
newer), take the rows as the source makes them now, and reduce them:

    $B available -l subtract --changed
    $B add -l subtract --replace KEY...
    $B reduce -l subtract --remaining

The column record of the results of a batch identifies the record of each of
its rows, and a cell RECORD.OUTPUT of a table file refers to the output of
that record, as such a row source fills it.

files.csv lists each file with its run, kind, role and sample. No raw file
and no SciCat dataset contains the role of its run, so a person adds it, in
one of two ways:
    a run table   keep the roles in a table of your own, a row per run, and
                  write files.csv again from it whenever runs arrive:
                  "files ... --with runs.xlsx -o files.csv". files.csv is then
                  generated: anything written in it by hand is lost.
    by hand       write files.csv once, "files ... -o files.csv", and add a
                  column role to it. files then does not overwrite it, so
                  that what you added is not lost: add a run that arrives
                  later by hand. Suits a set of runs that is complete.

workspace.json of the folder holds its proposal and its file source: "local",
the files of files.csv, or "scicat:PROFILE", the raw datasets of the proposal
in SciCat, with a login to the scitacean profile PROFILE at the first query.
Every command but files needs it. files writes it if it is missing, with the
proposal of --proposal, else "local", and the file source "local"; so does a
launch page when it makes a folder.

The status of a row:
    ready             no result yet; it can be reduced, unless the settings are invalid
    incomplete        it cannot be reduced: a value is missing or invalid, such as an
                      empty cell, or a record that it reads failed, was cancelled
                      or was cleared; the column failure states which
    running           submitted, not finished
    done              reduced with the cells and settings it has now
    settings changed  reduced, but a setting it uses changed since; --remaining
                      leaves it, --settings-changed adds it
    outdated          reduced, but a cell changed since, or the bound spec has
                      another version, or the settings are invalid, so not compared
    failed            the reduction failed; the column failure states why
    cancelled         the reduction was cancelled
    cleared           reduced, but its results were cleared; --remaining reduces it
                      again

The column newer names the newer result when the row that a cell or setting
reads was reduced again, such as an I(Q) with other q, and that result is
done. The status stays. To use it, set the cell in a table file that show
wrote and pass it to reduce as TABLE, or the setting with --set.

follow -l water: water follows its row source, and so do the batches that
followed before, with a step on each every --interval seconds (5). A step
adds the rows of the source that are complete and that water has not seen
before: a row that a person removed, or left out when making the batch, stays
out. Then it reduces each row that is ready and has no result. It never
changes a row of the batch table: a row added with the transmission run that
was newest then keeps it when a newer one arrives (compare rows SOURCE with
show). It does not reduce a failed row again (reduce --remaining does). A
step that did something on a batch writes a line, or with --json an object,
with "error" why the step raised (null if it did not):

    14:03:05 water: added 70011 | reducing 70011 | done 70009 | incomplete 70013
    {"time": "2026-11-23T14:03:05+01:00", "label": "water", "added": ["70011"],
     "reducing": ["70011"], "ended": {"70009": "done"}, "failure": {},
     "submit_errors": {}, "incomplete": ["70013"], "error": null}

ended: the status of each row whose reduction ended; failure, submit_errors: why. A
run counts once files.csv lists it: "files ... -o files.csv" brings it up to
date, also while follow runs. Ctrl-C, SIGTERM or the last of --steps ends
follow once the running reductions are done (exit status 0 or 3), but water
follows until stop: the next follow, or a page, goes on with the rows that
arrived meanwhile. One that stopped can follow again. A batch whose step
raised does not hold back the others. A second Ctrl-C ends follow at once:
the running reduction gets status failed ("the workspace ended while it
ran"), and the next command that opens the folder, show too, runs the
reductions not started and waits for them.

Exit status:
    0    done; after reduce or follow, every row of the batches is done
    1    an error, such as a folder that another process holds
    2    rejected, so nothing ran: a wrong command line, template or table
         file, or a row that cannot be reduced (without --remaining) or exported
    3    reduce, export-batch or follow left a row not done, such as one that
         failed or is incomplete; or --print-record found no row that is done
    130  follow ended at once by a second SIGINT (143: SIGTERM, 129: SIGHUP)

One process works on a folder at a time: a command fails on a folder that
another process holds, such as a page or a follow. Messages go to stderr.
"""
"""The description of ``essbatch --help``."""


_MAP_HELP = """Write the map of the specs of the folder: a block per spec bound, after
the specs whose outputs or batches it reads (except in a loop), with what
fills its parameters, what it gives, and what the folder lacks to reduce it:

    loki-subtract: Subtract background
      needs    sample: iofq of loki-iofq
               background: iofq of loki-iofq
      gives    iofq
      sources  subtracted
      batches  subtracted
      reads    subtracted reads runs (loki-run-summary)
               subtracted reads iofq (loki-iofq)
      missing  sample: no row of iofq has a result yet

needs    the parameters that hold a reference to a result or a file. A
         parameter that outputs may fill has a line per position in it
         that they fill, such as samples[].transmission, with those
         outputs as OUTPUT of SPEC; OUTPUT[]: one element of OUTPUT.
         "or a value": a value written in, or none, fills it too.
gives    the outputs.
sources  the row sources that make rows for it (see sources).
batches  the labels of its batches.
reads    the batches that the row sources of its batches read, as SOURCE
         reads LABEL (SPEC).
missing  required parameters that no result in the folder can fill yet,
         with why: no spec here gives it, there is no batch of a spec that
         gives it, or no row of such a batch has a result.

A line with nothing to list is left out. A batch that cannot be read is
reported on stderr and left out. needs covers only references to results and
files, missing only parameters without a default that only a reference fills:
template SPEC explains every parameter of a spec, also those that need a value
written in.

--dot writes the specs and the edges between them as Graphviz DOT; a dashed
edge is to a parameter that a value fills too. Draw it with Graphviz:

    essbatch -w FOLDER -a MODULE:NAME map --dot | dot -Tsvg > map.svg

essbatch --json map writes the map as JSON, with titles."""
"""The description of ``essbatch map --help``."""


class _UsageError(Exception):
    """A wrong command line, reported as argparse reports one: exit status 2."""


class _CommandError(Exception):
    """
    An error reported in one line, such as a folder that another process
    holds: exit status 1.
    """


def _imported(name: str) -> Any:
    """The object that ``package.module:NAME`` refers to; ``_UsageError`` if none."""
    try:
        return imported(name)
    except ValueError as error:
        raise _UsageError(str(error)) from None


def _app(name: str) -> App:
    """The application that ``name`` refers to; ``_UsageError`` if another thing."""
    try:
        return imported_app(name)
    except ValueError as error:
        raise _UsageError(str(error)) from None


def _catalogue(name: str) -> Callable[[str], Any]:
    """
    The function that ``name`` refers to, such as
    :func:`ess.batch.web.demo.fake_catalogue`; ``_UsageError`` if something else.
    """
    make = _imported(name)
    if not callable(make):
        raise _UsageError(
            f'{name} is a {type(make).__name__}, not a function from '
            'a proposal to its catalogue (ess.apps.scicat.Catalogue)'
        )
    return make


def _catalogue_of(name: str, make: Callable[[str], Any], proposal: str) -> Catalogue:
    """
    The catalogue that ``make``, the function of ``--catalogue name``, returns
    for ``proposal``; ``_UsageError`` if it returns another thing.
    """
    from ess.apps.scicat import Catalogue  # the extra scicat

    try:
        catalogue = make(proposal)
    except Exception as error:  # a real catalogue logs in, and may fail to
        raise _CommandError(f'{name}: {error_text(error)}') from None
    if not isinstance(catalogue, Catalogue):
        raise _UsageError(
            f'{name} gave a {type(catalogue).__name__}, not a catalogue '
            '(ess.apps.scicat.Catalogue)'
        )
    return catalogue


def _existing(text: str) -> Path:
    """The path of a file that exists; argparse rejects another."""
    path = Path(text)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f'{text}: no such file')
    return path


@dataclass(frozen=True)
class _Context:
    """
    What a command runs with: its arguments, the application of ``-a`` if
    the command needs it, and the client and definitions of the folder and
    the application bound for it, if the command opens it.
    """

    args: argparse.Namespace
    application: App | None = None
    folder: tuple[Client, FolderDefinitions, Bound] | None = None

    @property
    def app(self) -> App:
        if self.application is None:
            raise RuntimeError('the command needs no application')
        return self.application

    @property
    def client(self) -> Client:
        if self.folder is None:
            raise RuntimeError('the command does not open the folder')
        return self.folder[0]

    @property
    def bound(self) -> Bound:
        if self.folder is None:
            raise RuntimeError('the command does not open the folder')
        return self.folder[2]

    @functools.cached_property
    def manager(self) -> BatchManager:
        """
        The batches of the folder, made at the first use, so that a command
        has one ``Batch`` of each label. The rows of the specs that the
        application stages run through a stage, as on the page.
        """
        if self.folder is None:
            raise RuntimeError('the command does not open the folder')
        client, definitions, bound = self.folder
        return BatchManager(
            client,
            definitions=definitions,
            staged=self.app.staged,
            exports=bound.exports,
        )

    def batch(self, label: str) -> Batch:
        """The batch of ``label``; ``ValueError`` if the label has none."""
        return self.manager.batch(_known(self.manager, label))

    def intake(self) -> Intake:
        """The batches of the folder, with the row sources and the export sources."""
        return Intake(self.manager, sources=self.app.row_sources)


def _known(manager: BatchManager, label: str) -> str:
    """``label``; ``ValueError`` if no batch of ``manager`` has it."""
    if label not in manager.headers():
        raise ValueError(f'{label}: no batch has the label; batches lists them')
    return label


type _Result = pd.DataFrame | str | int
"""
What a command returns: a table or a text, to write; or the exit status of a
command that reported what it did as it ran.
"""


def _files(given: _Context) -> pd.DataFrame:
    """
    The files table of the folder (``files.csv``): of the files of the folder
    that READ knows, or, without READ, of the raw files of the proposal in the
    catalogue of ``-c``.

    Writes the folder's ``workspace.json`` if it is missing, with the proposal
    of ``--proposal``, else ``local``. That proposal must be the one of
    ``workspace.json`` if there is one, else of the history in ``log.jsonl``.
    """
    args = given.args
    folder = args.workspace
    if args.run_table is None and args.output is not None and args.output.exists():
        raise _UsageError(f'{args.output} exists, and may hold what a person added')
    written = (folder / WORKSPACE_FILE).is_file()
    if written:
        proposal = read_workspace_header(folder).proposal
        if args.proposal not in (None, proposal):
            raise _UsageError(
                f'{folder / WORKSPACE_FILE} holds the proposal {proposal}, '
                f'not {args.proposal}'
            )
    else:
        proposal = 'local' if args.proposal is None else args.proposal
        _check_history(folder / 'log.jsonl', proposal)
    if args.read is None:
        rows = _catalogue_files(given, proposal)
    else:
        read = _imported(args.read)
        if not callable(read):
            raise _UsageError(
                f'{args.read} is a {type(read).__name__}, not a function from the '
                'path of a file to its metadata'
            )
        rows = scan_folder(args.workspace, read)
    files = pd.DataFrame(rows, dtype=str).fillna('')
    if args.run_table is not None:
        files = described(files, read_text(args.run_table))
    if not written:
        header = Header(folder.resolve().name)
        write_workspace_header(folder, WorkspaceHeader(header, proposal))
    return files


def _check_history(log: Path, proposal: str) -> None:
    """
    ``_UsageError`` if the log file ``log`` holds history of another proposal
    than ``proposal``. Reads the file without holding it.
    """
    if not log.is_file():
        return
    events = Log.read(log)
    logged = {e.proposal for e in events if isinstance(e, Submitted | Opened)}
    if other := sorted(logged - {proposal}):
        raise _UsageError(
            f'{log} holds history of the proposal {", ".join(other)}, not '
            f'{proposal}; give that one with --proposal'
        )


def _catalogue_files(given: _Context, proposal: str) -> list[dict[str, Any]]:
    """The rows of the raw files of ``proposal`` in the catalogue of ``-c``."""
    args = given.args
    if args.catalogue is None:
        raise _UsageError('give READ, or the catalogue with -c to list its files')
    if proposal == 'local':
        raise _UsageError('give --proposal, whose files the catalogue lists')
    catalogue = _catalogue_of(args.catalogue, _catalogue(args.catalogue), proposal)
    from ess.apps.scicat import ScicatFiles, scan_catalogue  # the extra scicat

    try:
        return scan_catalogue(ScicatFiles(catalogue.client, proposal))
    except OSError as error:
        raise _CommandError(f'{args.catalogue}: {error_text(error)}') from None


def _names(given: _Context, names: Iterable[str]) -> list[str] | str:
    """``names`` as a list for JSON, else as text, separated by a space."""
    return list(names) if given.args.json else ' '.join(names)


def _specs(given: _Context) -> pd.DataFrame:
    """
    A row per spec bound, except the export specs: name, version, title, and
    the names of its outputs.
    """
    specs = [
        [spec.name, spec.version, spec.title, _names(given, spec.outputs.model_fields)]
        for spec in given.client.specs()
        if not is_export_spec(spec)
    ]
    return pd.DataFrame(specs, columns=['name', 'version', 'title', 'outputs'])


def _template(given: _Context) -> str:
    """A template of a spec to fill in, or the settings of a batch."""
    args = given.args
    if args.label is not None:
        return settings_text(given.batch(args.label), given.client.specs())
    try:
        spec = given.client.spec_named(args.spec)
    except KeyError as error:
        raise ValueError(f'{error.args[0]}; specs lists them') from None
    return template_to_fill(spec, given.client.specs(), given.app.row_sources)


def _report_failed(failed: Mapping[str, str]) -> None:
    """Write a line ``LABEL: why`` to stderr for each batch that cannot be read."""
    for label, why in failed.items():
        sys.stderr.write(f'{label}: {why}\n')


def _map(given: _Context) -> str:
    """
    The map of the workflows: as text, as DOT with ``--dot``, or as JSON. A
    batch that cannot be read is reported on stderr, except with ``--dot``.
    """
    intake = given.intake()
    if given.args.dot:
        specs = intake.manager.specs()
        return dot([s for s in specs if not is_export_spec(s)]) + '\n'
    _report_failed(intake.manager.read_each(lambda batch: batch.spec)[1])
    mapped = workspace_map(intake)
    if given.args.json:
        return mapped.model_dump_json(indent=2) + '\n'
    return _map_text(mapped)


def _map_text(mapped: WorkflowMap) -> str:
    """``mapped`` as a block per workflow, as ``essbatch map --help`` shows."""
    blocks = []
    for node in mapped.nodes:
        needs = []
        for need in node.needs:
            given = [
                f'{p.position}: {", ".join(_giver(g) for g in p.givers)}'
                f'{", or a value" if p.optional else ""}'
                for p in need.positions
                if p.givers
            ]
            needs += given or [need.name]
        lines = {
            'needs': needs,
            'gives': [', '.join(o.name for o in node.gives)],
            'sources': [', '.join(node.sources)],
            'batches': [', '.join(b.label for b in node.batches)],
            'reads': [
                f'{r.source} reads {r.batch.label} ({r.spec})' for r in node.reads
            ],
            'missing': [_missing(unmet) for unmet in node.unmet],
        }
        block = [f'{node.name}: {node.title}']
        for key, texts in lines.items():
            for n, text in enumerate(t for t in texts if t):
                block.append(f'  {key if n == 0 else "":9}{text}')
        blocks.append('\n'.join(block))
    return '\n\n'.join(blocks) + '\n'


def _giver(giver: Giver) -> str:
    """``giver`` as in a line of needs: ``'centre of loki-beam-centre'``."""
    return f'{giver.output}{"[]" if giver.element else ""} of {giver.spec}'


def _missing(unmet: Unmet) -> str:
    """``unmet`` as a line: the parameters, and what would fill them."""
    if not unmet.givers:
        why = 'no spec here gives it'
    elif not unmet.batches:
        why = f'needs a batch of {" or ".join(unmet.givers)}'
    else:
        labels = ' or '.join(b.label for b in unmet.batches)
        why = f'no row of {labels} has a result yet'
    return f'{", ".join(p.name for p in unmet.params)}: {why}'


def _row_sources(given: _Context) -> pd.DataFrame:
    """
    A row per row source: its name, what it fills, the tables that it reads,
    and its description.
    """
    sources = [
        [
            name,
            _names(given, source.source_columns),
            _reads(given, source),
            source.description,
        ]
        for name, source in given.app.sources.items()
    ]
    columns = ['name', 'source_columns', 'reads', 'description']
    return pd.DataFrame(sources, columns=columns)


def _reads(given: _Context, source: RowSource) -> list[dict[str, Any]] | str:
    """
    The tables that ``source`` reads, each with what is read of it, and for a
    batch whose outputs are read the specs bound that give them: as a list
    for JSON, else as text::

        files: the files table with run role; find: a batch of cli-find with
        the columns by and the outputs offset
    """
    tables: list[dict[str, Any]] = []
    for name, read in source.reads.items():
        if isinstance(read, FilesTable):
            tables.append(
                {'name': name, 'table': 'files', 'metadata': list(read.metadata)}
            )
            continue
        model = source.batches_read[name]
        columns = columns_read(model)
        specs: dict[str, None] = {}
        for binding in given.app.bindings:
            with suppress(ValueError):
                if outputs_read(model, binding.spec):
                    specs[binding.spec.name] = None
        tables.append(
            {
                'name': name,
                'table': 'batch',
                'specs': list(specs),
                'columns': list(columns),
                'outputs': [n for n in model.model_fields if n not in columns],
            }
        )
    return tables if given.args.json else '; '.join(map(_read_text, tables))


def _read_text(table: Mapping[str, Any]) -> str:
    """A table of :func:`_reads` as text."""
    if table['table'] == 'files':
        fields = ' '.join(table['metadata'])
        read = f' with {fields}' if fields else ''
        return f'{table["name"]}: the files table{read}'
    of = f' of {" or ".join(table["specs"])}' if table['specs'] else ''
    parts = [
        f'the {what} {" ".join(table[what])}'
        for what in ('columns', 'outputs')
        if table[what]
    ]
    return f'{table["name"]}: a batch{of} with {" and ".join(parts)}'


def _upstream(args: argparse.Namespace) -> dict[str, str]:
    """The batches of ``--upstream``, by name; ``ValueError`` for a name twice."""
    names = [name for name, _ in args.upstream]
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f'--upstream gives {", ".join(twice)} twice')
    return dict(args.upstream)


def _rows(given: _Context) -> pd.DataFrame:
    """The rows that the row source of the name given makes now."""
    args = given.args
    return given.intake().rows_of(args.source, upstream=_upstream(args))


def _batches(given: _Context) -> pd.DataFrame:
    """
    A row per batch. The results are not compared with the rows
    (``Batch.state(compare=False)``), which would resolve every row of every
    batch. A batch that cannot be read is reported on stderr, and its row has no
    spec and no counts.
    """
    intake = given.intake()

    def counted(batch: Batch) -> dict[str, Any]:
        states = batch.state(compare=False).values()
        return {
            'spec': batch.spec.name,
            'rows': len(states),
            'reduced': sum(s.result_readable for s in states),
            'row_source': intake.row_source(batch.label),
            'upstream': _pairs(given, intake.upstream(batch.label)),
        }

    read, failed = intake.manager.read_each(counted)
    _report_failed(failed)
    listed = [
        {'label': label, 'title': header.title}
        | read.get(label, {})
        | {'follows': label in intake.following}
        for label, header in intake.manager.headers().items()
    ]
    columns = [
        'label',
        'title',
        'spec',
        'rows',
        'reduced',
        'row_source',
        'upstream',
        'follows',
    ]
    return pd.DataFrame(listed, columns=columns).astype(
        {'rows': 'Int64', 'reduced': 'Int64'}
    )


def _pairs(given: _Context, upstream: Mapping[str, str]) -> dict[str, str] | str:
    """``upstream`` as an object for JSON, else as text: ``'runs=runs, iofq=iofq'``."""
    if given.args.json:
        return dict(upstream)
    return ', '.join(f'{name}={label}' for name, label in upstream.items())


def _table(batch: Batch, keys: list[str] | None = None) -> pd.DataFrame:
    """
    The rows of ``keys`` of ``batch``, or all, with what came of each. If the
    settings are invalid, it writes why to stderr.
    """
    states, errors = batch.shown(keys)
    if errors:
        sys.stderr.write(f'the settings are invalid: {SubmitError(errors)}\n')
    return frames.with_results(batch, states, keys)


def _show(given: _Context) -> pd.DataFrame:
    """The batch table of the label, with what came of each row."""
    return _table(given.batch(given.args.label))


def _reduce(given: _Context) -> pd.DataFrame:
    """
    Reduce the batch of the label, made first if the label has none; its batch
    table with what came of each row (:func:`.frames.reduce_batch`).
    """
    args, client = given.args, given.client
    label = args.label
    template_file, table_file = _template_and_table(args)
    template = None if template_file is None else load_template(template_file)
    manager = given.manager
    batch = manager.batch(label) if label in manager.headers() else None
    if batch is not None and args.source is not None:
        raise ValueError(f'{label}: the batch exists; --source makes a new batch')
    if batch is not None:
        spec = batch.spec
    elif template is None:
        raise ValueError(f'{label}: no batch has the label, so give a template')
    else:
        spec = manager.spec_named(template.spec.name)
    if table_file is not None:
        rows = read_table(table_file, spec.params, plain_outputs(spec))
    elif batch is not None:
        rows = batch.table()
    elif args.source is None:
        rows = pd.DataFrame(index=pd.Index([label], name=KEY))
    else:
        rows = None  # Intake takes them from the source
    settings = None
    if args.set:
        if template is None:  # then the batch exists
            template = Template(spec, params=batch.settings)
        template = _with_set(template, spec, dict(args.set))
    if template is not None:
        # Checked before anything is written.
        try:
            settings = checked_settings(spec, template)
        except ValueError as error:
            given = [str(template_file)] if template_file else []
            given += ['--set'] if args.set else []
            raise ValueError(f'{" and ".join(given)}: {error}') from None
    made = batch is None
    if batch is not None:
        batch.set_table(rows)
        if settings is not None:
            batch.settings = batch.settable(settings)
    elif args.source is not None:
        intake = Intake(manager, sources=given.app.row_sources)
        batch = intake.create(
            spec.name,
            title=label,
            source=args.source,
            choose=Range(args.first, args.last, later=args.later),
            settings=settings,
            label=label,
            upstream=_upstream(args),
        )
    else:
        batch = manager.create(
            spec.name, title=label, table=rows, settings=settings, label=label
        )
    try:
        return frames.reduce_batch(
            batch, remaining=args.remaining, settings_changed=args.settings_changed
        )
    except (SubmitError, ValueError):
        # A rejected reduction submits nothing, so the label is free again, unless a
        # record has the label after all.
        if made and not client.records(label=label):
            with suppress(DefinitionWriteError):  # the rejection is the error to report
                manager.remove(label)
        raise


def _with_set(
    template: Template, spec: WorkflowSpec[Any, Any], values: Mapping[str, Any]
) -> Template:
    """
    ``template`` with the values of ``--set``, read as the values of a
    template file; ``ValueError`` for a name that is no parameter of ``spec``.
    """
    if unknown := [n for n in values if n not in spec.params.model_fields]:
        raise ValueError(
            f'--set {", ".join(unknown)}: {spec.name} has no such parameter; '
            f'template {spec.name} lists them'
        )
    data = {'spec': SpecId.of(spec).model_dump(), 'params': values}
    try:
        given = template_of(data).params
    except ValueError as error:
        raise ValueError(f'--set: {error}') from None
    return Template(
        template.spec, params={**template.params, **given}, blanks=template.blanks
    )


def _set_error(error: str, values: Mapping[str, Any]) -> str:
    """
    ``error`` of settings, each part that names a value of ``--set`` after
    ``--set``::

        _set_error('format: not one of scipp-hdf5', {'format': 'pdf'})
        # '--set format: not one of scipp-hdf5'
    """
    parts = error.split('; ')
    return '; '.join(
        f'--set {part}' if part.partition(':')[0] in values else part for part in parts
    )


def _count(number: int, noun: str) -> str:
    """``number`` and ``noun``, plural unless one."""
    return f'{number} {noun}{"" if number == 1 else "s"}'


def _reduced(result: pd.DataFrame) -> int:
    """
    The exit status of reduce: 3 if a row is not done. It reports the rows with
    status ``settings changed`` or ``incomplete`` on stderr.
    """
    # Only --remaining leaves such rows: without it, an incomplete row is refused.
    if left := int((result['status'] == 'settings changed').sum()):
        sys.stderr.write(
            f'left {_count(left, "row")} with status settings changed: '
            'add --settings-changed to reduce them\n'
        )
    incomplete = result.loc[result['status'] == 'incomplete', 'failure']
    if len(incomplete):
        sys.stderr.write(
            f'left {_count(len(incomplete), "row")} with status incomplete, '
            'which cannot be reduced:\n'
            + ''.join(f'  {key}: {why}\n' for key, why in incomplete.items())
        )
    return 0 if all(result['status'] == 'done') else 3


def _export(given: _Context) -> pd.DataFrame:
    """
    Write the results of the rows of a table as scipp HDF5, or of a batch as
    it stands in the format of ``--format``, else the first of its spec; the
    table.
    """
    args = given.args
    if args.label is not None:
        table = _show(given)
        spec = given.manager.batch(args.label).spec
        offered = given.app.formats(spec.name)
        chosen = [w for w in offered if args.format in (None, w.name)]
        if not chosen:
            raise ValueError(
                f'--format {args.format}: {spec.name} is written as '
                f'{", ".join(w.name for w in offered)}'
            )
        write = by_writer(given.client, chosen[0])
    else:
        table = read_text(args.table)
        if KEY not in table.columns:
            raise ValueError(
                f'{args.table}: no column {KEY}, so reduce did not write it'
            )
        table = table.set_index(KEY)
        write = by_writer(given.client)
    export_table(given.client, table, args.directory, write)
    return table


def _export_batch(given: _Context) -> pd.DataFrame:
    """
    Make an export batch of the batch of the label by ``--to``, with the first
    settings of :func:`.export.create_export` and ``--set``, and export each
    row; its batch table with what came of each row, as ``reduce`` writes it.
    """
    args, client = given.args, given.client
    intake = given.intake()
    manager = intake.manager
    label = _known(manager, args.label)
    if (refused := export_refusal(intake, label, args.to)) is not None:
        raise ValueError(refused)
    spec = manager.spec_named(export_spec_name(manager.batch(label).spec.name, args.to))
    settings = None
    if args.set:
        template = _with_set(Template(spec, params={}), spec, dict(args.set))
        try:
            settings = checked_settings(spec, template)
        except ValueError as error:
            raise ValueError(_set_error(str(error), dict(args.set))) from None
    contact = None
    if args.to == 'catalogue':
        from ess.apps.scicat import principal_investigator

        make = given.bound.catalogue  # -c: _export_batch_check
        catalogue = _catalogue_of(args.catalogue, make, client.proposal)
        contact = principal_investigator(catalogue, client.proposal)
    export_label = args.as_label or f'{label}-{args.to}'
    if export_label in manager.headers():
        if label in intake.upstream(export_label).values():
            raise ValueError(
                f'{export_label}: the export batch exists; reduce -l '
                f'{export_label} exports its rows left, --as LABEL makes another'
            )
        raise ValueError(
            f'{export_label}: another batch has the label; --as LABEL gives another'
        )
    try:
        batch = create_export(
            intake,
            label,
            args.to,
            contact=contact,
            settings=settings,
            export_label=export_label,
        )
    except ValueError as error:
        raise ValueError(_set_error(str(error), dict(args.set))) from None
    try:
        return frames.reduce_batch(batch)
    except (SubmitError, ValueError) as error:
        # As reduce: a rejected export submits nothing, so the label is free again.
        if not client.records(label=batch.label):
            with suppress(DefinitionWriteError):
                manager.remove(batch.label)
        raise ValueError(_set_error(error_text(error), dict(args.set))) from None


def _available(given: _Context) -> pd.DataFrame:
    """
    The rows of the source of a batch that its batch table lacks, or with
    ``--changed`` those it has with other cells.
    """
    intake = given.intake()
    label = _known(intake.manager, given.args.label)
    if given.args.changed:
        return intake.changed_rows(label)
    return intake.available_rows(label)


def _add(given: _Context) -> pd.DataFrame:
    """
    Add rows of its source to a batch, or replace them; those rows, as
    ``show`` writes them.
    """
    args = given.args
    intake = given.intake()
    label = _known(intake.manager, args.label)
    intake.add_rows(label, args.keys, replace=args.replace)
    return _table(intake.manager.batch(label), args.keys)


def _remove(given: _Context) -> int:
    """
    Remove a batch, also one that an interrupted removal left, and report that
    its records stay.
    """
    label = given.args.label
    try:
        folder = given.manager.remove(label, clear=given.args.clear)
    except KeyError:
        raise ValueError(
            f'{label}: no batch has the label; batches lists them'
        ) from None
    records = len(given.client.records(label=label))
    deleted = '' if folder is None else f' and the files it exported, in {folder}'
    sys.stderr.write(
        f'removed {label}{deleted}; '
        + (
            f'its {_count(records, "record")} stay in the folder under the label, '
            'so a new batch takes another label\n'
            if records
            else 'it had no records, so the label is free\n'
        )
    )
    return 0


def _clear(given: _Context) -> int:
    """Clear the outputs of a batch, of rows of it, or of every record."""
    args = given.args
    if args.all:
        given.manager.clear()
        left = ', '.join(given.manager.exports())
        but = (
            f' except those of the export batches {left}, whose outputs are what '
            'they exported'
            if left
            else ''
        )
        sys.stderr.write(f'cleared the results of every record of the folder{but}\n')
        return 0
    batch = given.batch(args.label)
    if (method := export_method(batch.spec)) is not None:
        sys.stderr.write(f'cleared nothing in {args.label}: {not_cleared(method)}\n')
        return 0
    try:
        batch.clear(args.keys or None)
    except KeyError as error:
        raise ValueError(error.args[0]) from None
    rows = f'rows {" ".join(args.keys)} of ' if args.keys else ''
    sys.stderr.write(
        f'cleared the results of {rows}{args.label}; '
        f'reduce -l {args.label} --remaining computes them again\n'
    )
    return 0


def _stop(given: _Context) -> int:
    """End Follow on the batch of -l, or on every batch with --all."""
    args = given.args
    intake = given.intake()
    labels = intake.following if args.all else [_known(intake.manager, args.label)]
    stopped = [label for label in labels if label in intake.following]
    for label in stopped:
        intake.stop(label)
    if stopped:
        verb = 'follows' if len(stopped) == 1 else 'follow'
        sys.stderr.write(f'{", ".join(stopped)} {verb} no more\n')
    else:
        sys.stderr.write(
            'no batch followed\n' if args.all else f'{args.label} did not follow\n'
        )
    return 0


def _follow(given: _Context) -> int:
    """
    Let the batch of -l follow, if given, and run :func:`follow` on every
    batch that follows until Ctrl-C or SIGTERM, or for ``--steps``; 0 if every
    row of those batches is then done, else 3.
    """
    args = given.args
    intake = given.intake()
    if args.label is not None:
        intake.follow(_known(intake.manager, args.label))
    if not (labels := intake.following):
        raise ValueError('no batch follows: follow -l LABEL lets one follow')
    sys.stderr.write(
        f'following {", ".join(labels)}: a step every {args.interval:g} s'
        f'{"" if args.steps is None else f", {_count(args.steps, "step")}"}\n'
    )
    stop = threading.Event()

    def write_line(line: Mapping[str, Any]) -> None:
        now = datetime.now(UTC).astimezone()  # local time, with its offset
        line = {'time': now.isoformat(timespec='seconds'), **line}
        text = json.dumps(line, ensure_ascii=False) if args.json else _line_text(line)
        if text is not None:
            sys.stdout.write(f'{text}\n')
            sys.stdout.flush()

    with _stopped_by_signals(stop):
        follow(
            intake,
            write_line=write_line,
            pause=lambda: stop.wait(args.interval),
            stopped=stop.is_set,
            steps=args.steps,
        )
    status = 0
    for label in labels:
        states, _ = intake.manager.batch(label).shown()
        if left := sum(s.status != 'done' for s in states.values()):
            sys.stderr.write(
                f'{_count(left, "row")} of {label} not done: '
                f'show -l {label} states why\n'
            )
            status = 3
    return status


@contextmanager
def _stopped_by_signals(stop: threading.Event) -> Iterator[None]:
    """
    While open, the first SIGINT, SIGTERM or SIGHUP sets ``stop``, and the
    second ends the process at once, with 128 plus the number of the signal,
    without waiting for the threads that run reductions.
    """

    # It writes nothing through sys.stderr, which the main thread may be
    # writing to: Python raises on a reentrant call.
    def asked(number: int, frame: FrameType | None) -> None:
        if stop.is_set():
            os.write(2, b'ended at once\n')
            os._exit(128 + number)
        stop.set()

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = {number: signal.signal(number, asked) for number in signals}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@dataclass
class _Followed:
    """What :func:`follow` holds of one batch from one step to the next."""

    label: str
    batch: Batch
    running: dict[str, Record]
    """The records that run, by key."""
    shown: tuple[Mapping[str, str], list[str]] = ({}, [])
    """``submit_errors`` and ``incomplete`` as last written."""
    failed: str | None = None
    """What the step before raised, as reported."""

    def report(
        self,
        outcome: Step | Exception | None,
        write_line: Callable[[Mapping[str, Any]], None],
    ) -> None:
        """Report a step with ``outcome``, ``None`` for none, if it did something."""
        error = error_text(outcome) if isinstance(outcome, Exception) else None
        if fresh := error is not None and error != self.failed:
            sys.stderr.write(f'{self.label}: {step_failure(outcome)}\n')
        self.failed = error
        added: list[str] = []
        reducing: list[str] = []
        submit_errors, incomplete = self.shown
        if isinstance(outcome, Step):
            added = list(outcome.added)
            reducing = list(outcome.records)
            submit_errors = dict(outcome.submit_errors)
            incomplete = list(outcome.incomplete)
            self.running |= outcome.records
        ended = _ended(self.batch, self.running)
        if (
            added
            or reducing
            or ended['ended']
            or (submit_errors, incomplete) != self.shown
            or fresh
        ):
            self.shown = (submit_errors, incomplete)
            line = _line(added, reducing, ended, submit_errors, incomplete, error)
            write_line({'label': self.label, **line})

    def finish(self, write_line: Callable[[Mapping[str, Any]], None]) -> None:
        """Wait for the records that run, and report those that ended."""
        if self.running:
            self.batch.client.wait(list(self.running.values()))
            line = _line([], [], _ended(self.batch, self.running), *self.shown, None)
            write_line({'label': self.label, **line})


def follow(
    intake: Intake,
    *,
    write_line: Callable[[Mapping[str, Any]], None],
    pause: Callable[[], object],
    stopped: Callable[[], bool],
    steps: int | None = None,
) -> None:
    """
    Steps of Follow (:meth:`.intake.Intake.step`) on the batches that follow,
    with ``pause()`` between two, until ``stopped()`` or after ``steps``
    steps; then wait for the reductions that run, and return.

    After a step that did something on a batch, it calls ``write_line`` with
    a mapping::

        label       the label of the batch
        added       the rows that the step added, a list of keys
        reducing    the rows that it submitted
        ended       the status of each row whose reduction ended since
                    (RowState.status), by key; the reductions that ran at the
                    first step count too
        failure     why each of those failed or was cancelled, by key
        submit_errors  why each row could not be submitted, by key
        incomplete  the rows of the source that are not complete yet

        error       why the step raised, ``None`` if it did not

    A step did something if it added or submitted rows, if a reduction ended,
    if ``submit_errors`` or ``incomplete`` changed since ``write_line`` was last
    called on the batch, or if it raised another error than the step before.
    After the wait, it calls ``write_line`` with the reductions that ended
    meanwhile.

    The step of a batch may raise anything, as the code of the source may.
    The error is written to stderr (:func:`.intake.step_failure`), after the
    label, once while the message stays the same, and the next step tries
    again. A workspace that stopped (:class:`~ess.apps.errors.Stopped`) is
    raised, since no step can work on it.

    Parameters
    ----------
    intake:
        The intake, whose batches follow; ``ValueError`` if none does.
    pause:
        Waits between two steps, such as ``event.wait(seconds)``.
    stopped:
        Whether to end, asked before each step.
    steps:
        The number of steps, unbounded if not given.
    """
    if not (labels := intake.following):
        raise ValueError('no batch follows')
    followed = [_following(label, intake.manager.batch(label)) for label in labels]
    done = 0
    while steps is None or done < steps:
        if done:
            pause()
        if stopped():
            sys.stderr.write('stopping after the reductions that run\n')
            break
        done += 1
        stepped = intake.step()
        for held in followed:
            held.report(stepped.get(held.label), write_line)
    for held in followed:
        held.finish(write_line)


def _following(label: str, batch: Batch) -> _Followed:
    """What :func:`follow` holds of the batch ``label`` before its first step."""
    running = {
        key: state.record
        for key, state in batch.state(compare=False).items()
        if state.record is not None and state.record_status is Status.PENDING
    }
    return _Followed(label, batch, running)


def _line(
    added: list[str],
    reducing: list[str],
    ended: Mapping[str, Mapping[str, str]],
    submit_errors: Mapping[str, str],
    incomplete: list[str],
    error: str | None,
) -> dict[str, Any]:
    """A line of :func:`follow`, in its order."""
    return {
        'added': added,
        'reducing': reducing,
        **ended,
        'submit_errors': submit_errors,
        'incomplete': incomplete,
        'error': error,
    }


def _ended(batch: Batch, running: dict[str, Record]) -> dict[str, dict[str, str]]:
    """
    The status of each row of ``running`` whose reduction ended, as ``ended``,
    and why it failed or was cancelled, as ``failure``. It removes those rows
    from ``running``.
    """
    records = list(running.values())
    statuses = batch.client.status(records)
    ended = {
        key: record
        for (key, record), status in zip(running.items(), statuses, strict=True)
        if status is not Status.PENDING
    }
    for key in ended:
        del running[key]
    if not ended:
        return {'ended': {}, 'failure': {}}
    states, _ = batch.shown(list(ended))
    why = batch.client.failure(list(ended.values()))
    return {
        'ended': {key: states[key].status for key in ended},
        'failure': {key: w for key, w in zip(ended, why, strict=True) if w},
    }


def _line_text(line: Mapping[str, Any]) -> str | None:
    """
    A line of :func:`follow` as text for a person: its parts that are not
    empty, except the error, which stderr reports. ``None`` if no part is left.
    """

    def keys(names: Iterable[str], why: Mapping[str, str]) -> str:
        return ' '.join(
            f'{k} ({" ".join(why[k].split())})' if k in why else k for k in names
        )

    ended = line['ended']
    parts = [
        ('added', line['added'], {}),
        ('reducing', line['reducing'], {}),
        *(
            (status, [k for k, s in ended.items() if s == status], line['failure'])
            for status in dict.fromkeys(ended.values())
        ),
        ('submit errors', list(line['submit_errors']), line['submit_errors']),
        ('incomplete', line['incomplete'], {}),
    ]
    text = ' | '.join(f'{name} {keys(k, why)}' for name, k, why in parts if k)
    return f'{line["time"][11:19]} {line["label"]}: {text}' if text else None


def _label(command: argparse.ArgumentParser, *, required: bool, help: str) -> None:
    command.add_argument('-l', '--label', required=required, help=help)


def _files_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        'read',
        metavar='READ',
        nargs='?',
        help='package.module:NAME of a function from the path of a file to its '
        'metadata; without it, the raw files of the proposal in the catalogue of -c',
    )
    command.add_argument(
        '--proposal',
        help='the proposal of the folder, written to its workspace.json if that '
        'is missing; the later commands on the folder read it from there. It '
        'must be that of workspace.json if there is one, else of the history '
        'in log.jsonl (default: that of workspace.json, else local)',
    )
    command.add_argument(
        '--with',
        dest='run_table',
        type=_existing,
        metavar='TABLE',
        help='a run table: a row per run, by its column run or file, with its '
        'role, its sample, or any other column',
    )


def _template_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument('spec', nargs='?', metavar='SPEC', help='the name of a spec')
    _label(command, required=False, help='the label of a batch, in place of SPEC')


def _map_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        '--dot', action='store_true', help='write the edges as Graphviz DOT'
    )


def _map_check(args: argparse.Namespace) -> str | None:
    return 'give --json or --dot, not both' if args.json and args.dot else None


def _rows_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        'source', metavar='SOURCE', help='the name of a row source of -a/--app'
    )
    _upstream_argument(command, 'SOURCE')


def _upstream_argument(command: argparse.ArgumentParser, source: str) -> None:
    command.add_argument(
        '--upstream',
        type=_batch_read,
        action='append',
        default=[],
        metavar='NAME=LABEL',
        help=f'the batch LABEL that {source} reads as NAME, a batch in the '
        'column reads of sources; once per batch that it reads',
    )


def _batch_read(text: str) -> tuple[str, str]:
    """A NAME=LABEL of --upstream; argparse rejects another."""
    name, equals, label = text.partition('=')
    if not (name and equals and label):
        raise argparse.ArgumentTypeError(f'{text}: give NAME=LABEL')
    return name, label


def _show_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=True, help='the label of the batch')


def _print_record_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        '--print-record',
        action='store_true',
        help='write only the record of the one row of the batch to stdout, if '
        'it is done, else nothing and exit with 3; the table goes to -o if given',
    )


def _shown_arguments(command: argparse.ArgumentParser) -> None:
    _show_arguments(command)
    _print_record_argument(command)


def _remove_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=True, help='the label of the batch')
    command.add_argument(
        '--clear', action='store_true', help='clear the results of its records first'
    )


def _clear_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=False, help='the label of the batch')
    command.add_argument(
        'keys',
        metavar='KEY',
        nargs='*',
        help='the key of a row whose results to clear (default: every row)',
    )
    command.add_argument(
        '--all',
        action='store_true',
        help='clear the results of every record of the folder, also of removed batches',
    )


def _clear_check(args: argparse.Namespace) -> str | None:
    """What is wrong with the arguments of clear: -l LABEL or --all, not both."""
    if args.all == (args.label is not None):
        return 'give -l LABEL or --all, one of them'
    if args.all and args.keys:
        return 'KEY goes with -l LABEL'
    return None


_TEMPLATE_SUFFIXES = ('.yaml', '.yml', '.json')


def _reduce_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        'template',
        metavar='TEMPLATE',
        type=_existing,
        nargs='?',
        help=f'a template file of {_or(_TEMPLATE_SUFFIXES)} (see the command '
        'template); without it, the settings of the batch',
    )
    command.add_argument(
        'table',
        metavar='TABLE',
        type=_existing,
        nargs='?',
        help=f'the batch table: a table file of {", ".join(SUFFIXES)} with a '
        'column key and a column per parameter that differs between rows; '
        'without it, that of the batch. Given alone, it is told from TEMPLATE '
        'by its suffix',
    )
    _label(command, required=True, help='the label of the batch')
    command.add_argument(
        '--source',
        metavar='NAME',
        help='make a new batch of the rows of the row source NAME in '
        '-a/--app that are complete now; not with a table file',
    )
    _upstream_argument(command, 'the row source of --source')
    command.add_argument(
        '--first', metavar='KEY', help='with --source, the rows from the row KEY on'
    )
    command.add_argument(
        '--last', metavar='KEY', help='with --source, the rows up to the row KEY'
    )
    command.add_argument(
        '--later',
        action='store_true',
        help='with --source, no rows now: follow adds the rows that are '
        'complete from now on, and add adds any',
    )
    command.add_argument(
        '--remaining',
        action='store_true',
        help=(
            'reduce only the rows that are not done, except those with status '
            'settings changed or incomplete'
        ),
    )
    command.add_argument(
        '--settings-changed',
        action='store_true',
        help='with --remaining, reduce the rows with status settings changed too',
    )
    command.add_argument(
        '--set',
        type=_setting,
        action='append',
        default=[],
        metavar='NAME=VALUE',
        help='set the parameter NAME to VALUE, written as in a template, on top '
        'of TEMPLATE, else of the settings of the batch; repeatable',
    )
    _print_record_argument(command)


def _or(words: Sequence[str]) -> str:
    """``words`` as a choice: ``'.csv, .tsv or .xlsx'``."""
    return ' or '.join(filter(None, [', '.join(words[:-1]), words[-1]]))


def _template_and_table(args: argparse.Namespace) -> tuple[Path | None, Path | None]:
    """
    The files TEMPLATE and TABLE of reduce, told apart by suffix, so that a
    table given alone is not taken for the template.
    """
    given = [f for f in (args.template, args.table) if f is not None]
    templates = [f for f in given if f.suffix.lower() in _TEMPLATE_SUFFIXES]
    tables = [f for f in given if f.suffix in SUFFIXES]
    takes = f'TEMPLATE takes {_or(_TEMPLATE_SUFFIXES)}; TABLE takes {_or(SUFFIXES)}'
    if other := [str(f) for f in given if f not in templates and f not in tables]:
        raise _UsageError(f'{", ".join(other)}: neither TEMPLATE nor TABLE: {takes}')
    if len(templates) > 1:
        json = any(f.suffix.lower() == '.json' for f in templates)
        raise _UsageError(
            f'{" and ".join(map(str, given))}: both taken for TEMPLATE: {takes}'
            + (': a table file cannot be .json' if json else '')
        )
    if len(tables) > 1:
        raise _UsageError(
            f'{" and ".join(map(str, given))}: both taken for TABLE: {takes}'
        )
    return next(iter(templates), None), next(iter(tables), None)


def _setting(text: str) -> tuple[str, Any]:
    """A NAME=VALUE of --set, VALUE read as YAML; argparse rejects another."""
    name, equals, value = text.partition('=')
    if not (name and equals):
        raise argparse.ArgumentTypeError(f'{text}: give NAME=VALUE')
    try:
        return name, yaml.safe_load(value)
    except yaml.YAMLError as error:
        raise argparse.ArgumentTypeError(f'{text}: {error}') from None


def _export_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        'table',
        metavar='TABLE',
        type=_existing,
        nargs='?',
        help='a table file that reduce or show wrote; or -l',
    )
    command.add_argument(
        'directory', metavar='DIRECTORY', type=Path, help='the folder to write to'
    )
    _label(
        command,
        required=False,
        help='the label of a batch, in place of TABLE: its rows as they stand',
    )
    command.add_argument(
        '--format',
        metavar='FORMAT',
        help='with -l, the format to write, one that template lists for the '
        'export spec to files; the first that -a gives for the spec, or '
        'scipp-hdf5, if not given. The rows of TABLE are written as scipp-hdf5',
    )


def _export_batch_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=True, help='the label of the batch to export')
    command.add_argument(
        '--to',
        required=True,
        choices=EXPORT_METHODS,
        help='files: a folder per row in the exports folder of the workspace; '
        'catalogue: a dataset per row in SciCat, which needs -c',
    )
    command.add_argument(
        '--as',
        dest='as_label',
        metavar='LABEL',
        help='the label of the export batch; that of -l with -files or '
        '-catalogue added, if not given',
    )
    command.add_argument(
        '--set',
        type=_setting,
        action='append',
        default=[],
        metavar='NAME=VALUE',
        help='set the parameter NAME to VALUE, written as in a template, on top '
        'of the first settings, such as dataset_name or format; quote a text '
        "with braces, as in a template: --set \"dataset_name='{name} 2'\"; "
        'repeatable',
    )


def _available_arguments(command: argparse.ArgumentParser) -> None:
    _show_arguments(command)
    command.add_argument(
        '--changed',
        action='store_true',
        help='the rows of the batch that the source now makes with other cells, '
        'with a column changed that names those columns',
    )


def _add_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=True, help='the label of the batch')
    command.add_argument(
        'keys', metavar='KEY', nargs='+', help='the key of a row that available lists'
    )
    command.add_argument(
        '--replace',
        action='store_true',
        help='set the cells that the source makes, of rows that the batch has, '
        'as "available --changed" lists them',
    )


def _seconds(text: str) -> float:
    """A number of seconds, 0 or more; argparse rejects another."""
    with suppress(ValueError):
        if math.isfinite(seconds := float(text)) and seconds >= 0:
            return seconds
    raise argparse.ArgumentTypeError(f'{text}: give a number of seconds, 0 or more')


def _steps(text: str) -> int:
    """A number of steps, 1 or more; argparse rejects another."""
    with suppress(ValueError):
        if (steps := int(text)) >= 1:
            return steps
    raise argparse.ArgumentTypeError(f'{text}: give a number of steps, 1 or more')


def _follow_arguments(command: argparse.ArgumentParser) -> None:
    _label(
        command,
        required=False,
        help='the label of a batch to follow too (default: only those that follow)',
    )
    command.add_argument(
        '--interval',
        type=_seconds,
        default=5.0,
        metavar='SECONDS',
        help='the seconds between two steps (default: 5)',
    )
    command.add_argument(
        '--steps',
        type=_steps,
        metavar='N',
        help='do N steps, wait for the reductions, and exit',
    )


def _stop_arguments(command: argparse.ArgumentParser) -> None:
    _label(command, required=False, help='the label of the batch')
    command.add_argument(
        '--all', action='store_true', help='stop every batch that follows'
    )


def _stop_check(args: argparse.Namespace) -> str | None:
    """What is wrong with the arguments of stop: -l LABEL or --all, not both."""
    if args.all == (args.label is not None):
        return 'give -l LABEL or --all, one of them'
    return None


def _with_app(name: str) -> Callable[[argparse.Namespace], str | None]:
    """A check that -a/--app is given to the command ``name``."""
    return lambda args: None if args.app else f'{name} needs -a/--app'


def _export_batch_check(args: argparse.Namespace) -> str | None:
    """A check that -c/--catalogue is given for an export to the catalogue."""
    if args.to == 'catalogue' and not args.catalogue:
        return 'export-batch --to catalogue needs -c/--catalogue'
    return None


def _one_of(first: str, second: str) -> Callable[[argparse.Namespace], str | None]:
    """A check that exactly one of two arguments is given, by their names."""

    def check(args: argparse.Namespace) -> str | None:
        given = [n for n in (first, second) if getattr(args, n) is not None]
        if len(given) != 1:
            return f'give {first.upper()} or -l LABEL, one of them'
        return None

    return check


def _reduce_check(args: argparse.Namespace) -> str | None:
    if args.settings_changed and not args.remaining:
        return '--settings-changed needs --remaining'
    try:
        _, table = _template_and_table(args)
    except _UsageError as error:
        return str(error)
    if table is not None and args.source:
        return 'give a table file or --source, not both'
    if args.source is None and (args.first or args.last or args.later):
        return '--first, --last and --later pick rows of --source'
    if args.source is None and args.upstream:
        return '--upstream gives the batches that --source reads'
    return None


@dataclass(frozen=True)
class _Command:
    """
    A command of ``essbatch``.

    ``output`` is what ``run`` returns, to write to ``-o`` or stdout: a
    ``'table'``, as a table file or JSON, or ``'yaml'`` or ``'text'``, a text.
    With ``output=None``, the command writes as it runs, and ``run`` returns
    its exit status. ``check`` returns what is wrong with the arguments,
    before anything runs. ``status`` returns the exit status of what was
    written. ``folder``: the command opens the
    folder, so it needs the application. ``laid_out``: the description is
    shown with its line breaks, as written.
    """

    run: Callable[[_Context], _Result]
    description: str
    arguments: Callable[[argparse.ArgumentParser], None] = lambda _: None
    check: Callable[[argparse.Namespace], str | None] = lambda _: None
    status: Callable[[Any], int] = lambda _: 0
    output: Literal['table', 'yaml', 'text'] | None = 'table'
    folder: bool = True
    laid_out: bool = False


_COMMANDS = {
    'files': _Command(
        _files,
        description='Write the files table of the folder (files.csv): a row '
        'per file that READ knows, or, without READ, per raw file of the '
        'proposal in the catalogue of -c (SciCat), at the path of its dataset, '
        'such as /ess/raw/... The folder then opens only where that path is '
        'mounted. If workspace.json of the folder is missing, it writes it, '
        'with the proposal of --proposal, else local, and the file source local; '
        'every later command reads it. Without --with, it does not overwrite an -o '
        'that exists, since a person may have added to it. It replaces -o at '
        'once and does not open the folder, so it runs while follow holds the '
        'folder, and follow then sees the runs it adds.',
        arguments=_files_arguments,
        folder=False,
    ),
    'specs': _Command(
        _specs,
        description='List the specs that the bindings bind, one per row: name, '
        'version, title and the names of its outputs.',
    ),
    'map': _Command(
        _map,
        description=_MAP_HELP,
        arguments=_map_arguments,
        check=_map_check,
        output='text',
        laid_out=True,
    ),
    'template': _Command(
        _template,
        description='Write a template of SPEC to fill in, with a comment on each '
        'parameter: whether it is required or its default, what it accepts, '
        'and what it is. Or, with -l, the settings of the batch of LABEL, as a '
        'template for reduce.',
        arguments=_template_arguments,
        check=_one_of('spec', 'label'),
        output='yaml',
    ),
    'sources': _Command(
        _row_sources,
        description='List the row sources of -a/--app by name, with the '
        'parameters that each fills for each row, the tables that it reads, '
        'and what a row is. A table read is the files table, with the fields '
        'of the metadata read, or a batch, with the columns and outputs read '
        'of it, and the specs that give those outputs.',
        check=_with_app('sources'),
        folder=False,
    ),
    'rows': _Command(
        _rows,
        description='Write the rows that the row source SOURCE makes from the '
        'files now, and from the batches of --upstream for a source that reads '
        'a batch. It writes no batch.',
        arguments=_rows_arguments,
    ),
    'batches': _Command(
        _batches,
        description='List the batches of the folder: label, title, spec, number '
        'of rows, how many have a completed result (current or not: show lists '
        'which rows are done), the row source it was made from, the batches '
        'that the source reads, as NAME=LABEL, and whether it follows that '
        'source.',
    ),
    'show': _Command(
        _show,
        description='Write the batch table of LABEL, with the columns '
        'status, record, failure and newer, and a column per output of text '
        'or a number, as reduce writes it. It '
        'reduces nothing.',
        arguments=_shown_arguments,
    ),
    'reduce': _Command(
        _reduce,
        description='Make the batch of LABEL if it has none: of the rows of '
        '--source, of the table file TABLE, or else of one row keyed by LABEL. '
        'For a batch that exists, TEMPLATE replaces its settings and TABLE its '
        'batch table. Then reduce every row that can be reduced, or with '
        '--remaining the rows not done, and write the batch table with the '
        'columns status, record, failure and newer, and a column per output '
        'of text or a number. An invalid '
        'TEMPLATE or TABLE changes nothing. If a row then cannot be submitted, '
        'nothing is reduced: a new batch is removed again, and a batch that '
        'exists keeps the TEMPLATE and TABLE given. With --remaining, the rows '
        'that cannot be reduced are left instead and listed on stderr with why, '
        'and the others are reduced. Earlier records stay in the folder.',
        arguments=_reduce_arguments,
        check=_reduce_check,
        status=_reduced,
    ),
    'export': _Command(
        _export,
        description='Write the result of each row whose reduction completed '
        '(status done, settings changed or outdated) of the table file '
        'TABLE, each output as scipp HDF5, or of the batch of LABEL as it '
        'stands, in the format of --format, to a folder of its key in DIRECTORY, '
        'which it replaces whole, with the record as _record.json; and write '
        'the rows. It makes no export batch: export-batch does.',
        arguments=_export_arguments,
        check=_one_of('table', 'label'),
    ),
    'export-batch': _Command(
        _export_batch,
        description='Make an export batch of the batch of LABEL: a row per row '
        'of LABEL that has a result, done or with changed settings. Its first '
        'settings name each dataset by the title of LABEL and the name of the '
        'row, and with -c give the principal investigator of the proposal as '
        'owner and contact; --set changes them. Then export each row, to a '
        'folder of the exports folder or to SciCat, and write the batch table '
        'as reduce does, with what the export wrote, such as the folder or the '
        'identifier of the dataset. A row exported to SciCat is never exported '
        'again. reduce -l on the export batch exports the rows left.',
        arguments=_export_batch_arguments,
        check=_export_batch_check,
        status=_reduced,
    ),
    'available': _Command(
        _available,
        description='List the rows that the row source of the batch of LABEL '
        'makes now and its batch table lacks, with a column incomplete: whether a '
        'parameter that the source fills is empty. follow adds a row once it '
        'is complete, unless the batch left it out when made or a person '
        'removed it; add adds any. With --changed, list instead the rows of the '
        'batch table that the source now makes with another cell, such as a '
        'row whose can is named in the run table since, or reads a result that '
        'was reduced again; add --replace sets them so.',
        arguments=_available_arguments,
    ),
    'add': _Command(
        _add,
        description='Add the rows of KEY, as the row source of the batch of '
        'LABEL makes them now, to its batch table, and write them as show does. '
        'It reduces nothing. An incomplete row of the source is added with its '
        'cell empty, and stays incomplete until a person fills it: follow changes '
        'no row of the batch table. With --replace, each KEY is a row of the '
        'batch, and its cells at the columns that the source makes are set as '
        'the source makes them now; its other cells stay. A row whose cells '
        'changed has status outdated, and reduce --remaining reduces it; '
        'follow does not. An incomplete row of the source replaces no row.',
        arguments=_add_arguments,
    ),
    'follow': _Command(
        _follow,
        description='Let the batch of LABEL follow its row source, if given, '
        'and do a step on every batch that follows every SECONDS until Ctrl-C '
        'or SIGTERM, or for N steps; then wait for the running reductions. '
        'A batch steps after every batch that its source reads. A step '
        'adds the rows of the source that are complete and that the batch has '
        'not seen before, and reduces the rows that are ready and have no '
        'result. It writes a line per batch and step that did something, an '
        'object with --json. The batches still follow when the command exits: '
        'stop ends that.',
        arguments=_follow_arguments,
        output=None,
    ),
    'stop': _Command(
        _stop,
        description='End Follow on the batch of LABEL, or with --all on every '
        'batch, and report which batches followed.',
        arguments=_stop_arguments,
        check=_stop_check,
        output=None,
    ),
    'clear': _Command(
        _clear,
        description='Delete the stored results of the records of the batch of '
        'LABEL, or of its rows KEY, or with --all of every record of the folder, '
        'to free disk space. A record stays, with its request and its status: '
        'show gives the row status cleared, and reduce --remaining reduces it '
        'again, as a new record. A row of another batch that reads a cleared '
        'result is incomplete. '
        'Nothing is cleared while a record is running or a running record reads '
        'it.',
        arguments=_clear_arguments,
        check=_clear_check,
        output=None,
    ),
    'remove': _Command(
        _remove,
        description='Remove the batch of LABEL: its batch table, settings and '
        'what it stores of its row source; for an export batch to files, its '
        'folder of exports (a dataset stays in the catalogue). Its records stay in '
        'the folder, under the label, so a new batch takes another label. With '
        '--clear, the results of its records are cleared first (see clear).',
        arguments=_remove_arguments,
        output=None,
    ),
}
"""The commands by name, in the order of a first session."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='essbatch',
        description=_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        '-w',
        '--workspace',
        type=Path,
        default=Path(),
        help='the folder, with its files.csv (default: here)',
    )
    parser.add_argument(
        '-a',
        '--app',
        metavar='MODULE:NAME',
        help='the application (ess.batch.App): the bindings, row sources and '
        'writers; every command except files needs it',
    )
    parser.add_argument(
        '-c',
        '--catalogue',
        metavar='MODULE:NAME',
        help='a function from the proposal to the catalogue to export to '
        '(ess.apps.scicat.Catalogue), for export-batch --to catalogue and files '
        'without READ; export-batch reads the default owner and contact from it',
    )
    parser.add_argument(
        '--json',
        action='store_true',
        help='write tables as JSON: a list of objects, one per row, with the '
        'key as a field and null for an empty cell; follow: an object per '
        'line; map: the map, with titles',
    )
    commands = parser.add_subparsers(
        dest='command',
        required=True,
        metavar='COMMAND',
        help='a command above; COMMAND --help explains it',
    )
    for name, command in _COMMANDS.items():
        sub = commands.add_parser(
            name,
            description=command.description,
            formatter_class=argparse.RawDescriptionHelpFormatter
            if command.laid_out
            else argparse.HelpFormatter,
        )
        command.arguments(sub)
        if command.output is None:
            continue
        sub.add_argument(
            '-o',
            '--output',
            type=Path,
            help={
                'table': f'the file to write, of {", ".join(SUFFIXES)}, or .json '
                'with --json (default: stdout)',
                'yaml': 'the YAML file to write (default: stdout)',
                'text': 'the file to write (default: stdout)',
            }[command.output],
        )
    return parser


def _cell(value: Any) -> Any:
    """A cell as a JSON value: ``None`` if empty, else a Python value."""
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or value is pd.NA or value == '':
        return None
    if isinstance(value, float) and value != value:
        return None
    return value


def _write(result: pd.DataFrame | str, args: argparse.Namespace) -> None:
    """Write text (a template, a map), or a table as a table file or as JSON."""
    if isinstance(result, pd.DataFrame) and not args.json:
        write_table(result, sys.stdout if args.output is None else args.output)
        return
    if isinstance(result, pd.DataFrame):
        if result.index.name is not None:
            result = result.reset_index()
        rows = [
            {name: _cell(value) for name, value in row.items()}
            for row in result.to_dict('records')
        ]
        result = json.dumps(rows, indent=2, ensure_ascii=False, default=str) + '\n'
    if args.output is None:
        sys.stdout.write(result)
    else:
        replace_at_once(args.output, lambda path: path.write_text(result))


def _opened(given: _Context, command: _Command) -> _Result:
    """Run ``command`` on the folder, which it opens and closes."""
    args = given.args
    folder = args.workspace
    table = folder / 'files.csv'
    try:
        header = read_workspace_header(folder)
    except ValueError as error:  # such as none: names the command that writes it
        raise _UsageError(str(error)) from None
    if header.files == 'local' and table.is_file():
        try:  # as read once, so that a files table in error is rejected
            folder_files(folder)
        except FileNotFoundError as error:
            raise ValueError(f'files.csv lists {error}, which does not exist') from None
        except ValueError as error:
            raise ValueError(f'files.csv: {error}') from None
    allowed = file_sources([header.files])  # logs in at the first query
    # The catalogue of -c is called at the first export to it.
    catalogue = None if args.catalogue is None else _catalogue(args.catalogue)
    bound = given.app.bind(exports=exports_root(folder), catalogue=catalogue)
    try:
        client, definitions = open_workspace(
            folder, header, bound.bindings, allowed=allowed
        )
    except RuntimeError as error:  # another process holds the folder
        raise _CommandError(str(error)) from None
    with client:
        opened = (client, definitions, bound)
        return command.run(_Context(args, given.app, opened))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command, and return its exit status (see :data:`_HELP`)."""
    parser = _parser()
    args = parser.parse_args(argv)
    command = _COMMANDS[args.command]
    try:
        if command.output == 'table' and args.output is not None:
            suffixes = ('.json',) if args.json else SUFFIXES
            if args.output.suffix not in suffixes:
                raise _UsageError(
                    f'{args.output}: write a file of {", ".join(suffixes)}'
                )
        if command.folder and args.app is None:
            # a workspace goes on with pending records, which need their bindings
            raise _UsageError('-a/--app is required: the application of the workspace')
        if (wrong := command.check(args)) is not None:
            raise _UsageError(wrong)
        if args.catalogue is not None:
            _catalogue(args.catalogue)  # rejected before the folder is opened
        given = _Context(args, None if args.app is None else _app(args.app))
        # A name of the command line, so rejected before the folder is opened,
        # also while another process holds it.
        source = getattr(args, 'source', None)
        if source is not None and source not in given.app.row_sources:
            raise _UsageError(not_registered(source, given.app.row_sources))
        result = _opened(given, command) if command.folder else command.run(given)
    except _UsageError as error:
        parser.error(str(error))
    except _CommandError as error:
        sys.stderr.write(f'{error}\n')
        return 1
    except DefinitionWriteError as error:
        sys.stderr.write(f'not written: {error}\n')
        return 1
    except Stopped as error:
        sys.stderr.write(f'{error}\n')
        return 1
    except (SubmitError, ValueError) as error:  # also definitions of another format
        sys.stderr.write(
            f'{error_text(error)}\n'
        )  # a ValidationError of the source too
        return 2
    if isinstance(result, int):
        return result
    if getattr(args, 'print_record', False):
        if args.output is not None:
            _write(result, args)
        return _print_record(result)
    _write(result, args)
    return command.status(result)


def _print_record(table: pd.DataFrame) -> int:
    """
    Write the record of the one row of ``table`` to stdout if it is done: 0.
    Else write why not to stderr: 3.
    """
    if len(table) != 1:
        why = f'the batch has {_count(len(table), "row")}, not one'
    elif (status := table['status'].iloc[0]) != 'done':
        why = f'its row {table.index[0]} has status {status}'
        if failure := table['failure'].iloc[0]:
            why += f': {failure}'
    else:
        sys.stdout.write(f'{table["record"].iloc[0]}\n')
        return 0
    sys.stderr.write(f'no record printed: {why}\n')
    return 3


if __name__ == '__main__':
    sys.exit(main())
