# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
What the pages of all batches share, without HTTP: :class:`Pages`.

The objects of the page, the state each one owns, and the lock:
``README.md`` in this folder.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.apps.client import Client
from ess.apps.fields import Fields
from ess.apps.listing import Listing
from ess.apps.records import Status
from ess.spec import WorkflowSpec, field_types

from ..app import App, create_first
from ..corrections import CorrectedFiles
from ..definition import FolderDefinitions
from ..intake import Intake
from ..manager import BatchManager
from ..reduction import Batch
from ..source import Range, RowSource, can_read, fits
from ..table import read_table
from ..workflow_map import (
    BatchChoice,
    Param,
    WorkflowMap,
    givers,
    workflow_map,
)
from ..workspaces import WorkspaceHeader
from ..writing import Writing
from . import forms, view
from .errors import (
    NotFound,
    Rejected,
    reject_on_error,
    request_error_text,
)
from .last_step import LastStep
from .models import (
    BatchCounts,
    Batches,
    BatchRow,
    Made,
    NewBatch,
    Notice,
    SourceChoice,
    SourceRows,
    SpecChoice,
)
from .page import Page
from .runs import Runs
from .tempfiles import read_file

if TYPE_CHECKING:
    from ess.apps.scicat import Catalogue
    from ess.apps.writers import Writer

    from ..plots import Draw
    from ..publish import Publisher


class _Lock:
    """
    A reentrant lock that refuses to be taken once :attr:`closed` is set.

    Raises :class:`~.errors.Rejected` then.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.closed = False

    def __enter__(self) -> None:
        self._lock.acquire()
        if self.closed:
            self._lock.release()
            raise Rejected('The workspace is closed. Open it on the launch page.')

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


class Pages:
    """
    What the pages of the batches of ``intake.manager`` share.

    Each public method takes :attr:`lock`, which a caller may hold already.

    Parameters
    ----------
    intake:
        The row sources and Follow; its manager holds the batches.
    interval:
        The seconds between two steps of Follow, for the timer of
        :func:`~.api.create_app`.
    title:
        The title of the application.
    draw:
        The function that draws results (:data:`~ess.batch.plots.Draw`), by
        spec name.
    files:
        The file source of the client, in which a person corrects runs.
    marks:
        The fields of a run that a person corrects, as a pydantic model.
    folder:
        The location of the data shown in the header, such as a folder path.
    writers:
        The writers that the tab "Output" offers, by spec name, in addition
        to :data:`~ess.apps.writers.SCIPP_HDF5`.
    catalogue:
        The catalogue to publish results to (:class:`~..publish.Publisher`).
        Without it, the page has no button "Publish" and no column
        "Published". With it, the default owner and contact of the output
        options are the principal investigator of the proposal, read from
        the catalogue once, here.

    Attributes
    ----------
    lock:
        The reentrant lock of every request, step of Follow and count. Once
        the pages are closed (:meth:`close`), taking it raises
        :class:`~.errors.Rejected`, so every later request is rejected.
    runs:
        The files listed, for the pickers and the Runs view of every page.
    last_step:
        The outcome of the last step of Follow on each batch, for its page.
    """

    def __init__(
        self,
        intake: Intake,
        *,
        interval: float = 5.0,
        title: str = '',
        draw: Mapping[str, Draw] | None = None,
        files: CorrectedFiles | None = None,
        marks: type[BaseModel] | None = None,
        folder: str = '',
        writers: Mapping[str, Sequence[Writer]] | None = None,
        catalogue: Catalogue | None = None,
    ) -> None:
        self.intake = intake
        writers = {} if writers is None else writers
        self.publisher: Publisher | None = None
        if catalogue is None:
            self.writing = Writing(intake.manager, writers)
        else:
            from ess.apps.scicat import principal_investigator  # needs the extra scicat

            from ..publish import Publisher

            proposal = intake.manager.client.proposal
            self.writing = Writing(
                intake.manager, writers, principal_investigator(catalogue, proposal)
            )
            self.publisher = Publisher(self.writing, catalogue)
        self.interval = interval
        self.title = title
        self.draw = {} if draw is None else draw
        self.folder = folder
        self.lock = _Lock()
        self.runs = Runs(
            intake.manager.client,
            self.lock,
            marks=marks,
            corrected=files,
            titles=self.titles,
        )
        self.last_step = LastStep(intake, interval)
        self._pages: dict[str, Page] = {}

    def page(self, label: str) -> Page:
        """
        The page of ``label``, created at the first call.

        Raises :class:`~.errors.NotFound` if no batch has the label, and
        :class:`~.errors.Rejected` if its batch cannot be loaded, such as when
        the workspace binds no spec of its name or its batch table cannot be
        read.
        """
        with self.lock:
            self.check(label)
            if (page := self._pages.get(label)) is None:
                try:
                    page = Page(self, label)
                except (ValueError, OSError) as error:
                    raise Rejected(f'Cannot show {label}: {error}') from None
                self._pages[label] = page
            return page

    def titles(self) -> dict[str, str]:
        """The title of each batch, by label."""
        with self.lock:
            return {k: h.title for k, h in self.intake.manager.headers().items()}

    def check(self, label: str) -> None:
        """
        Raise :class:`~.errors.NotFound` unless a batch has ``label``.

        If none has, the page of ``label`` is dropped: a batch created later
        with the label gets a new page.
        """
        with self.lock:
            if label not in self.intake.manager.headers():
                self._pages.pop(label, None)
                raise NotFound(f'There is no batch {label}.')

    def home(self) -> str | None:
        """
        The label of the only batch that follows, else of the only batch.

        ``None`` otherwise, so that ``/`` lists the batches.
        """
        with self.lock:
            labels = self.intake.following or tuple(self.intake.manager.headers())
            return labels[0] if len(labels) == 1 else None

    def tick(self) -> None:
        """
        Run one step of Follow on each batch that follows
        (:meth:`~ess.batch.Intake.step`).

        Then the page of each of these batches shows the changes, if it is
        open. Otherwise the files are listed again, so that every page shows
        the new files at its next poll. If the step of a batch raises, its
        page shows the error, and the next step tries again.
        """
        # Under the lock, so that a tick that waited for a request sees its
        # effect: no step after "Stop following" or after the pages closed. No
        # exception, not even one whose message raises, may end the timer.
        with suppress(Exception), self.lock:
            stepped = self.intake.step()
            for label, outcome in stepped.items():
                self.last_step.record(label, outcome)
            if any(label not in self._pages for label in stepped):
                self.runs.list_again()
            for label in stepped:
                if (page := self._pages.get(label)) is not None:
                    page.after_step()

    def batches(self) -> Batches:
        """The batches, as the Batches view of each page lists them."""
        with self.lock:
            rows = [
                BatchRow(
                    label=label,
                    title=header.title,
                    description=header.description,
                    follows=label in self.intake.following,
                )
                for label, header in self.intake.manager.headers().items()
            ]
            return Batches(
                application=self.title,
                runs=self.runs.revision,
                rows=rows,
            )

    def sources(self) -> list[SourceChoice]:
        """
        The choices of the form "New batch".

        Each registered row source comes with the specs that it can fill
        (:func:`~ess.batch.source.fits`). A row source that reads a batch
        comes with the batches it can read (:func:`~ess.batch.source.can_read`),
        which may be none. A row source is left out if it can fill no spec.
        The last choice is no row source, with every spec. The parameters
        offered as columns are the source columns, then each other parameter
        whose cell the page can edit.
        """
        with self.lock:
            specs = self._specs()
            listing = self.runs.listing
            batches = self._batches()

            def choice(name: str | None, source: RowSource | None) -> SourceChoice:
                source_columns = () if source is None else source.source_columns
                read = (
                    None
                    if source is None or source.reads is None
                    else [spec for spec in specs if can_read(source, spec)]
                )
                return SourceChoice(
                    name=name,
                    source_columns=list(source_columns),
                    specs=[
                        _spec_choice(spec, source_columns, listing)
                        for spec in specs
                        if source is None or fits(source, spec)
                    ],
                    reads=None if read is None else ' or '.join(s.title for s in read),
                    upstream=[
                        b
                        for b, spec in batches
                        if source is not None and can_read(source, spec)
                    ],
                )

            given = [choice(n, s) for n, s in self.intake.sources.items()]
            return [c for c in given if c.specs] + [choice(None, None)]

    def map(self) -> WorkflowMap:
        """
        The map of the specs bound, a node per name, with the row sources and
        the batches of each (:func:`~ess.batch.workflow_map.workflow_map`).

        A batch that cannot be loaded is left out.
        """
        with self.lock:
            read, _ = self._read_each(
                lambda batch: any(
                    s.result_readable for s in batch.state(compare=False).values()
                )
            )
            return workflow_map(
                self._specs(),
                self.intake.sources,
                self._batches(),
                {label for label, readable in read.items() if readable},
            )

    def givers(self, name: str) -> dict[str, list[str]]:
        """
        The titles of the workflows whose outputs may fill each parameter of
        the spec ``name``, by its position
        (:func:`~ess.batch.workflow_map.givers`).
        """
        with self.lock:
            specs = self._specs()
            titles = {spec.name: spec.title for spec in specs}
            return {
                param: [titles[g] for g in given]
                for (consumer, param), given in givers(specs).items()
                if consumer == name
            }

    def _specs(self) -> list[WorkflowSpec[Any, Any]]:
        """The spec of each name bound, in the version a new batch gets."""
        client = self.intake.manager.client
        names = dict.fromkeys(spec.name for spec in client.specs())
        return [client.spec_named(name) for name in names]

    def _batches(self) -> list[tuple[BatchChoice, WorkflowSpec[Any, Any]]]:
        """Each batch with its spec, except those that cannot load."""
        headers = self.intake.manager.headers()
        specs, _ = self._read_each(lambda batch: batch.spec)
        return [
            (BatchChoice(label=label, title=headers[label].title), spec)
            for label, spec in specs.items()
        ]

    def _read_each[T](
        self, read: Callable[[Batch], T]
    ) -> tuple[dict[str, T], dict[str, str]]:
        """
        ``read`` of each batch, by label, and why each batch failed that could
        not be loaded or read, such as one whose batch table cannot be read.
        """
        manager = self.intake.manager
        found: dict[str, T] = {}
        failed: dict[str, str] = {}
        for label in manager.headers():
            try:
                value = read(manager.batch(label))
            except (ValueError, OSError) as error:
                failed[label] = request_error_text(error)
                continue
            found[label] = value
        return found, failed

    def rows_of(
        self,
        source: str,
        first: str | None = None,
        last: str | None = None,
        later: bool = False,
        upstream: str | None = None,
    ) -> SourceRows:
        """
        The rows of the row source ``source`` now, from the results of the
        batch ``upstream`` if it reads a batch, each marked for a new batch of
        ``Range(first, last, later)`` (:meth:`~ess.batch.Intake.marked`).

        Raises :class:`~.errors.Rejected` if no row source has that name, if
        ``upstream`` does not fit it, if the range is invalid, or if the
        source raises.
        """
        with self.lock:
            with reject_on_error():
                given = self.intake.marked(source, Range(first, last, later), upstream)
            return view.listed(given, self.intake.sources[source].source_columns)

    def create(self, new: NewBatch, file: tuple[str, bytes] | None = None) -> Made:
        """
        Create the batch of ``new`` in one call, so that an error leaves no
        batch.

        With ``new.source``, the batch holds the rows of
        ``Range(new.first, new.last, new.later)`` among the rows of the source
        complete now (:meth:`~ess.batch.Intake.create`), which reads the
        batch ``new.upstream`` if it reads one. With a table
        ``file``, given as name and content, it holds the rows of the file.
        Otherwise it holds no rows. Each of ``new.parameter_columns`` that is
        not a source column becomes an empty column. With ``new.follow``, the
        batch follows.

        The batch starts with the settings of the batch ``new.settings_from``,
        else with the settings that the application gives its spec. A setting
        at a parameter column stays, and applies to each row whose cell is
        empty. The :class:`Intake` drops the settings at source columns.

        Raises :class:`~.errors.Rejected` if ``new.settings_from`` is no
        batch, if the file, the manager, the :class:`Intake` or the source
        raises, or if the definitions cannot be written.
        """
        with self.lock, reject_on_error('The batch was not made'):
            manager = self.intake.manager
            settings = None
            if (other := new.settings_from) is not None:
                if other not in manager.headers():
                    raise ValueError(f'there is no batch {other} to start from')
                settings = manager.batch(other).settings
            rows = None
            if file is not None:
                name, content = file
                params = manager.spec_named(new.spec).params
                try:
                    rows = read_file(name, content, lambda p: read_table(p, params))
                except ValueError as error:
                    raise ValueError(f'{name}: {error}') from None
            elif new.source is not None:
                batch = self.intake.create(
                    new.spec,
                    title=new.title,
                    description=new.description,
                    source=new.source,
                    choose=Range(new.first, new.last, new.later),
                    parameter_columns=new.parameter_columns,
                    settings=settings,
                    follow=new.follow,
                    upstream=new.upstream,
                )
                return Made(label=batch.label)
            batch = manager.create(
                new.spec,
                title=new.title,
                description=new.description,
                table=rows,
                parameter_columns=new.parameter_columns,
                settings=settings,
            )
        return Made(label=batch.label)

    def remove(self, label: str, *, clear: bool = False) -> Notice:
        """
        Remove the batch ``label`` (:meth:`~ess.batch.BatchManager.remove`).

        Its definitions are deleted and its records stay. With ``clear``, the
        outputs of its records are cleared first. If it follows, it stops. A
        :class:`~.page.Page` of the batch handed out before raises
        :class:`~.errors.NotFound` from then on.

        Raises :class:`~.errors.NotFound` if no batch has the label, and
        :class:`~.errors.Rejected` if the clear is refused or the definitions
        cannot be written.
        """
        with self.lock:
            self.check(label)
            title = self.intake.manager.headers()[label].title
            with reject_on_error('The batch was not removed'):
                self.intake.manager.remove(label, clear=clear)
            self._pages.pop(label, None)
            self.last_step.forget(label)
            cleared = ' and cleared its outputs' if clear else ''
            return Notice(notice=f'Removed {title}{cleared}.')

    def clear(self) -> Notice:
        """
        Clear the outputs of every record of the workspace
        (:meth:`~ess.batch.BatchManager.clear`).

        Raises :class:`~.errors.Rejected` if the manager raises.
        """
        with self.lock, reject_on_error('Nothing was cleared'):
            self.intake.manager.clear()
        return Notice(
            notice='Cleared the outputs of every batch. Reduce computes them again.'
        )

    def close(self) -> None:
        """
        Reject every later request and step of Follow, so that the workspace
        can be closed: no reduction is submitted and no definition written
        after. Which batches follow stays stored, so that they follow again
        once the workspace is opened again.

        Raises :class:`~.errors.Rejected`, and changes nothing, if a record of
        the workspace is pending.
        """
        with self.lock:
            client = self.intake.manager.client
            pending = client.status(client.records()).count(Status.PENDING)
            if pending == 1:
                raise Rejected(
                    'A reduction has not ended. Cancel it, or wait until it ends.'
                )
            if pending:
                raise Rejected(
                    f'{pending} reductions have not ended. Cancel them, or wait '
                    'until they end.'
                )
            self.lock.closed = True

    def counts(self) -> BatchCounts:
        """
        The number of rows of each batch by status, and the files that each
        batch refers to (:meth:`~ess.batch.Batch.files`).

        The state of each batch is read as its page reads it
        (:meth:`~ess.batch.Batch.shown`), without asking its row source. A
        batch that cannot be loaded, such as one whose batch table cannot be
        read, has its reason in ``failed`` and no files.
        """
        with self.lock:
            read, failed = self._read_each(
                lambda batch: (batch.shown()[0], batch.files())
            )
            return BatchCounts(
                rows={
                    label: dict(Counter(s.status for s in states.values()))
                    for label, (states, _) in read.items()
                },
                files={
                    label: sorted(ref.file for ref in named)
                    for label, (_, named) in read.items()
                },
                failed=failed,
            )


def pages_of(
    app: App,
    client: Client,
    files: CorrectedFiles,
    definitions: FolderDefinitions,
    header: WorkspaceHeader,
    *,
    interval: float = 5.0,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
    catalogue: Callable[[str], Catalogue] | None = None,
) -> Pages:
    """
    The pages of the batches of a workspace that was opened, of ``app``.

    If the workspace has no batch, such as after a person removed the last one,
    it gets the first batches of ``app`` for its file source
    (:attr:`~ess.batch.App.first`).

    Parameters
    ----------
    interval:
        The seconds between two steps of Follow.
    settings:
        The settings that a new batch starts with, by spec name.
    catalogue:
        Returns the catalogue of the proposal of the workspace, to publish
        results to (:class:`Pages`). ``None``: no publishing.
    """
    manager = BatchManager(
        client, definitions=definitions, settings=settings, staged=app.staged
    )
    intake = Intake(manager, sources=app.sources)
    if not manager.headers():
        kind = header.files.partition(':')[0]
        create_first(intake, app.first.get(kind, ()))
    return Pages(
        intake,
        interval=interval,
        title=app.title,
        draw=app.draw,
        files=files,
        marks=app.marks,
        folder=header.header.title,
        writers=app.writers,
        catalogue=None if catalogue is None else catalogue(client.proposal),
    )


def _spec_choice(
    spec: WorkflowSpec[Any, Any], source_columns: Sequence[str], listing: Listing
) -> SpecChoice:
    """
    ``spec`` as a choice for a row source with ``source_columns``: these
    first, then each other parameter whose cell the page can edit.
    """
    form = Fields(spec.params, listing)
    edited = forms.edited(form)
    named = [*source_columns, *(n for n in edited if n not in source_columns)]
    fields = spec.params.model_fields
    return SpecChoice(
        name=spec.name,
        title=spec.title,
        params=[Param(name=n, title=form.titles[n]) for n in named],
        default_columns=[
            n
            for n in edited
            if fields[n].is_required()
            and field_types.holds_marker(fields[n].rebuild_annotation())
        ],
    )
