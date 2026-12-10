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
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.apps.client import Client
from ess.apps.fields import Fields
from ess.apps.listing import Listing
from ess.apps.records import Record, Status
from ess.apps.writers import SCIPP_HDF5
from ess.spec import WorkflowSpec, field_types

from ..app import App, create_first
from ..definition import FolderDefinitions
from ..export import (
    ExportMethod,
    create_export,
    export_method,
    export_spec_name,
    export_title,
    is_export_spec,
    runs_once,
)
from ..intake import Intake
from ..manager import BatchManager
from ..reduction import record_name
from ..source import FilesTable, Range, RowSource, can_fill, can_read, columns_read
from ..table import read_table
from ..workflow_map import (
    Param,
    WorkflowMap,
    batch_choices,
    workflow_map,
    workspace_map,
)
from ..workspaces import WorkspaceHeader
from ..writing import Writing
from . import forms, view
from .chain import levels
from .errors import (
    NotFound,
    Rejected,
    reject_on_error,
)
from .last_step import LastStep
from .listing import SafeListing
from .models import (
    BatchCounts,
    Batches,
    BatchRow,
    Chain,
    ExportChoice,
    Linked,
    Made,
    NewBatch,
    Notice,
    SourceChoice,
    SourceRows,
    SpecChoice,
)
from .page import Page
from .tempfiles import read_file

if TYPE_CHECKING:
    from ess.apps.plotting import View
    from ess.apps.scicat import Catalogue
    from ess.apps.writers import Person, Writer

    from ..publish import Publisher


_NO_PROPOSAL = 'local'
"""The proposal of a workspace that has none (:class:`~ess.batch.WorkspaceHeader`)."""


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
    views:
        The views of results (:class:`~ess.apps.plotting.View`), by spec name.
        The first is the default.
    folder:
        The location of the data shown in the header, such as a folder path.
    writers:
        The writers by which a page downloads results and an export spec
        writes them, by spec name, in addition to
        :data:`~ess.apps.writers.SCIPP_HDF5` (:meth:`downloads`).
    description_templates:
        The description template of the results of each spec, by spec name
        (:meth:`~ess.batch.writing.Writing.description_template`).
    catalogue:
        The catalogue to publish results to (:class:`~..publish.Publisher`).
        Without it, the page has no button "Publish" and no column
        "Published". With it, the default owner and contact of the export
        options are the principal investigator of the proposal, read from
        the catalogue once, here.

    Attributes
    ----------
    lock:
        The reentrant lock of every request, step of Follow and count. Once
        the pages are closed (:meth:`close`), taking it raises
        :class:`~.errors.Rejected`, so every later request is rejected.
    last_step:
        The outcome of the last step of Follow on each batch, for its page.
    """

    def __init__(
        self,
        intake: Intake,
        *,
        interval: float = 5.0,
        title: str = '',
        views: Mapping[str, Sequence[View]] | None = None,
        folder: str = '',
        writers: Mapping[str, Sequence[Writer]] | None = None,
        description_templates: Mapping[str, str] | None = None,
        catalogue: Catalogue | None = None,
    ) -> None:
        self.intake = intake
        writers = {} if writers is None else writers
        self._writers = writers
        self.publisher: Publisher | None = None
        self.catalogue = catalogue is not None
        self.contact: Person | None = None
        if catalogue is None:
            self.writing = Writing(
                intake.manager, writers, description_templates=description_templates
            )
        else:
            from ess.apps.scicat import principal_investigator  # needs the extra scicat

            from ..publish import Publisher

            proposal = intake.manager.client.proposal
            contact = principal_investigator(catalogue, proposal)
            self.contact = contact
            self.writing = Writing(
                intake.manager,
                writers,
                contact,
                description_templates=description_templates,
            )
            self.publisher = Publisher(self.writing, catalogue)
        self.interval = interval
        self.title = title
        self.views = {} if views is None else views
        self.folder = folder
        self.lock = _Lock()
        self._listing = SafeListing(intake.manager.client, origin=self._origin())
        self.last_step = LastStep(intake, interval)
        self._pages: dict[str, Page] = {}

    def downloads(self, spec: WorkflowSpec[Any, Any]) -> list[Writer]:
        """
        The writers by which the page of a batch of ``spec`` downloads results,
        the default first: those of the application, then
        :data:`~ess.apps.writers.SCIPP_HDF5`. None for an export spec, whose
        results are what it wrote.
        """
        if is_export_spec(spec):
            return []
        return [*self._writers.get(spec.name, ()), SCIPP_HDF5]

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

    @property
    def listing(self) -> SafeListing:
        """
        What the client listed at the last :meth:`list_again`, for the
        pickers of every page.
        """
        return self._listing

    def list_again(self) -> None:
        """Replace :attr:`listing` with what the client lists now."""
        with self.lock:
            self._listing = SafeListing(
                self.intake.manager.client,
                previous=self._listing,
                origin=self._origin(),
            )

    def _origin(self) -> Callable[[Record], str | None]:
        """
        Names a record of a batch by its row and the title of its batch now,
        such as ``row 70001 of Cans``.
        """
        titles = self.titles()

        def origin(record: Record) -> str | None:
            if record.label is None:
                return None
            return record_name(record, lambda label: titles.get(label, label))

        return origin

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
                self.list_again()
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
                    export=self._export_method(label),
                    **self._made_from(label),
                )
                for label, header in self.intake.manager.headers().items()
            ]
            return Batches(application=self.title, rows=rows)

    def _made_from(self, label: str) -> dict[str, Any]:
        """The row source of the batch of ``label`` and the batches that it reads."""
        # The page of the batch shows why its source.json cannot be read. The
        # list of every page must not fail with it.
        try:
            return {
                'row_source': self.intake.row_source(label),
                'upstream': self.intake.upstream(label),
            }
        except ValueError:
            return {}

    def _export_method(self, label: str) -> ExportMethod | None:
        """The export method of the batch ``label``; ``None`` if it is no export."""
        try:
            return export_method(self.intake.manager.batch(label).spec)
        except (ValueError, OSError):  # the page of the batch shows why
            return None

    def chain(self, label: str, batches: Sequence[BatchRow]) -> Chain:
        """
        The chain of the batch ``label`` among ``batches``, as :meth:`batches`
        lists them.

        The levels leave out the export batches, except ``label``. The
        export batches of ``label`` follow in :attr:`.Chain.exports`.
        """
        with self.lock:
            reads = {
                b.label: list(b.upstream.values())
                for b in batches
                if b.export is None or b.label == label
            }
            upstream, downstream = levels(label, reads)
            shown = next((b for b in batches if b.label == label), None)
            exports = (
                []
                if shown is None or shown.export is not None
                else _exports_of(label, batches)
            )
            return Chain(
                upstream=[
                    [self._linked(n, batches) for n in level] for level in upstream
                ],
                shown=self._linked(label, batches),
                downstream=[
                    [self._linked(n, batches) for n in level] for level in downstream
                ],
                exports=[self._linked(b.label, batches) for b in exports],
            )

    def _linked(self, label: str, batches: Sequence[BatchRow]) -> Linked:
        manager = self.intake.manager
        if label not in manager.headers():
            return Linked(label=label)
        try:
            workflow = manager.batch(label).spec.title
        except (ValueError, OSError):  # the page of the batch shows why
            workflow = ''
        proposal = manager.client.proposal
        if not self._reads_files(label) or proposal == _NO_PROPOSAL:
            proposal = None
        listed = next((b for b in batches if b.label == label), None)
        if listed is None or listed.export is None:
            return Linked(label=label, workflow=workflow, proposal=proposal)
        return Linked(
            label=label,
            workflow=workflow,
            proposal=proposal,
            export=listed.export,
            chip=_chip(listed, batches),
            exported=self._exported(label),
        )

    def _exported(self, label: str) -> tuple[int, int] | None:
        """The rows of the export batch ``label`` that are done, and all its rows."""
        try:
            states, _ = self.intake.manager.batch(label).shown()
        except Exception:  # the page of the batch shows why
            return None
        done = sum(s.status == 'done' for s in states.values())
        return done, len(states)

    def export_methods(self, label: str) -> list[ExportChoice]:
        """
        The export methods that "+ Export" offers for the batch ``label``:
        files, and the catalogue if the pages have one and no export batch of
        ``label`` exports to it. None for a batch whose spec cannot be
        exported, and for an export batch.
        """
        with self.lock:
            manager = self.intake.manager
            try:
                spec = manager.batch(label).spec
            except (ValueError, OSError):  # the page of the batch shows why
                return []
            bound = {s.name for s in manager.specs()}
            if is_export_spec(spec):
                return []
            listed = self.batches().rows
            taken = {b.export for b in _exports_of(label, listed)}
            offered: list[ExportChoice] = []
            for method, title in _METHODS.items():
                if export_spec_name(spec.name, method) not in bound:
                    continue
                if method == 'catalogue' and (not self.catalogue or method in taken):
                    continue
                offered.append(ExportChoice(method=method, title=title))
            return offered

    def export(self, label: str, method: ExportMethod) -> Made:
        """
        Make an export batch of the batch ``label`` by ``method``
        (:func:`~ess.batch.export.create_export`), with the principal
        investigator as owner and contact if the pages have a catalogue.

        Its title is that of :func:`~ess.batch.export.create_export`, with a
        number after it if another batch has that title.

        Raises :class:`~.errors.NotFound` if no batch has ``label``, and
        :class:`~.errors.Rejected` if "+ Export" does not offer ``method``
        (:meth:`export_methods`) or the batch layer raises.
        """
        with self.lock:
            self.check(label)
            if method not in {c.method for c in self.export_methods(label)}:
                title = self.intake.manager.headers()[label].title
                raise Rejected(
                    f'The batch was not made: {title} is not exported to '
                    f'{_METHODS[method]} here.'
                )
            with reject_on_error('The batch was not made'):
                batch = create_export(
                    self.intake,
                    label,
                    method,
                    contact=self.contact,
                    title=self._free_title(export_title(self.titles()[label], method)),
                )
            return Made(label=batch.label)

    def _free_title(self, title: str) -> str:
        """``title``, or ``title`` and the first number that no batch has with it."""
        taken = set(self.titles().values())
        n, free = 1, title
        while free in taken:
            n += 1
            free = f'{title} {n}'
        return free

    def _reads_files(self, label: str) -> bool:
        """Whether the row source of the batch of ``label`` reads the files table."""
        try:
            name = self.intake.row_source(label)
        except ValueError:  # the page of the batch shows why
            return False
        source = None if name is None else self.intake.sources.get(name)
        return source is not None and any(
            isinstance(read, FilesTable) for read in source.reads.values()
        )

    def sources(self) -> list[SourceChoice]:
        """
        The choices of the form "New batch".

        Each registered row source comes with the specs that it can fill
        (:func:`~ess.batch.source.can_fill`), and, for each batch that it
        reads, the batches that it can read
        (:func:`~ess.batch.workflow_map.batch_choices`), which may be none. A
        row source is left out if it can fill no spec. The last choice is no
        row source, with every spec. The parameters offered as columns are
        the source columns, then each other parameter whose cell the page can
        edit. Export specs are not offered (:func:`~ess.batch.export.is_export_spec`),
        so neither are the export sources, which fill only them.
        """
        with self.lock:
            manager = self.intake.manager
            specs = [s for s in manager.specs() if not is_export_spec(s)]
            listing = self.listing
            batches = batch_choices(manager, self.intake.sources)

            def choice(name: str | None, source: RowSource | None) -> SourceChoice:
                source_columns = () if source is None else source.source_columns
                return SourceChoice(
                    name=name,
                    source_columns=list(source_columns),
                    specs=[
                        _spec_choice(spec, source_columns, listing)
                        for spec in specs
                        if source is None or can_fill(source, spec)
                    ],
                    reads={
                        read: _batch_read(model, specs)
                        for read, model in (
                            {} if source is None else source.batches_read
                        ).items()
                    },
                    upstream={} if name is None else batches[name],
                )

            given = [choice(n, s) for n, s in self.intake.sources.items()]
            return [c for c in given if c.specs] + [choice(None, None)]

    def map(self) -> WorkflowMap:
        """
        The map of the specs bound, with the row sources and the batches of
        each (:func:`~ess.batch.workflow_map.workspace_map`).
        """
        with self.lock:
            return workspace_map(self.intake)

    def givers(self, name: str) -> dict[str, list[str]]:
        """
        The titles of the workflows whose outputs may fill each position in
        the parameters of the spec ``name``, by position
        (:attr:`~ess.batch.workflow_map.Position.givers`). No export spec
        gives.
        """
        with self.lock:
            specs = [
                s
                for s in self.intake.manager.specs()
                if s.name == name or not is_export_spec(s)
            ]
            mapped = workflow_map(specs, self.intake.sources, [], set())
        titles = {spec.name: spec.title for spec in specs}
        return {
            p.position: list(dict.fromkeys(titles[g.spec] for g in p.givers))
            for node in mapped.nodes
            if node.name == name
            for need in node.needs
            for p in need.positions
        }

    def rows_of(
        self,
        source: str,
        first: str | None = None,
        last: str | None = None,
        later: bool = False,
        upstream: Mapping[str, str] | None = None,
    ) -> SourceRows:
        """
        The rows of the row source ``source`` now, from the batches of
        ``upstream``, each marked for a new batch of
        ``Range(first, last, later)`` (:meth:`~ess.batch.Intake.marked`).
        ``upstream`` holds the label of each batch that the source reads, by
        its name in :attr:`~ess.batch.RowSource.reads`.

        Raises :class:`~.errors.Rejected` if no row source has that name, if
        ``upstream`` does not fit it, if the range is invalid, or if the
        source raises.
        """
        with self.lock:
            with reject_on_error():
                given = self.intake.marked(source, Range(first, last, later), upstream)
            found = self.intake.sources[source]
            return view.listed(given, found.source_columns, found.notes)

    def create(self, new: NewBatch, file: tuple[str, bytes] | None = None) -> Made:
        """
        Create the batch of ``new`` in one call, so that an error leaves no
        batch.

        With ``new.source``, the batch holds the rows of
        ``Range(new.first, new.last, new.later)`` among the rows of the source
        complete now (:meth:`~ess.batch.Intake.create`), which reads the
        batches of ``new.upstream``. With a table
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
                spec = manager.spec_named(new.spec)
                outputs = tuple(spec.outputs.model_fields)
                try:
                    rows = read_file(
                        name, content, lambda p: read_table(p, spec.params, outputs)
                    )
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
            manager = self.intake.manager
            title = manager.headers()[label].title
            kept = clear and _runs_once(manager, label)
            with reject_on_error('The batch was not removed'):
                manager.remove(label, clear=clear)
            self._pages.pop(label, None)
            self.last_step.forget(label)
            if kept:
                cleared = ', and kept its outputs: a row of it runs once'
            else:
                cleared = ' and cleared its outputs' if clear else ''
            return Notice(notice=f'Removed {title}{cleared}.')

    def clear(self) -> Notice:
        """
        Clear the outputs of every record of the workspace
        (:meth:`~ess.batch.BatchManager.clear`).

        Raises :class:`~.errors.Rejected` if the manager raises.
        """
        with self.lock, reject_on_error('Nothing was cleared'):
            manager = self.intake.manager
            manager.clear()
            kept = any(runs_once(spec) for spec in manager.specs())
        but = ', except the exports to the catalogue' if kept else ''
        return Notice(
            notice=f'Cleared the outputs of every batch{but}. Reduce computes them '
            'again.'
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
        The number of rows of each batch by status.

        The state of each batch is read as its page reads it
        (:meth:`~ess.batch.Batch.shown`), without asking its row source. A
        batch that cannot be loaded, such as one whose batch table cannot be
        read, has its reason in ``failed``.
        """
        with self.lock:
            read, failed = self.intake.manager.read_each(lambda batch: batch.shown()[0])
            return BatchCounts(
                rows={
                    label: dict(Counter(s.status for s in states.values()))
                    for label, states in read.items()
                },
                failed=failed,
            )


_METHODS: dict[ExportMethod, str] = {
    'files': 'Files on the server',
    'catalogue': 'SciCat',
}
"""The title of each export method in the menu "+ Export"."""

_CHIPS: dict[ExportMethod, str] = {
    'files': 'Files export',
    'catalogue': 'SciCat export',
}


def _exports_of(label: str, batches: Sequence[BatchRow]) -> list[BatchRow]:
    """The export batches among ``batches`` that read the batch ``label``."""
    return [b for b in batches if b.export is not None and label in b.upstream.values()]


def _chip(export: BatchRow, batches: Sequence[BatchRow]) -> str:
    """The text of the chip of ``export``, an export batch (:attr:`.Linked.chip`)."""
    read = list(export.upstream.values())
    siblings = [
        b
        for b in batches
        if b.export == export.export and list(b.upstream.values()) == read
    ]
    return export.title if len(siblings) > 1 else _CHIPS[export.export]  # type: ignore[index]


def _runs_once(manager: BatchManager, label: str) -> bool:
    """Whether a row of the batch ``label`` runs once; not if it cannot be read."""
    try:
        return manager.batch(label).once
    except (ValueError, OSError):
        return False


def pages_of(
    app: App,
    client: Client,
    definitions: FolderDefinitions,
    header: WorkspaceHeader,
    *,
    interval: float = 5.0,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
    catalogue: Callable[[str], Catalogue] | None = None,
    exports: Path | None = None,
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
    exports:
        The exports root that the workspace was bound with (:meth:`.App.bind`),
        whose folder of a batch goes when the batch is removed.
    """
    manager = BatchManager(
        client,
        definitions=definitions,
        settings=settings,
        staged=app.staged,
        exports=exports,
    )
    intake = Intake(manager, sources=app.row_sources)
    if not manager.headers():
        kind = header.files.partition(':')[0]
        create_first(intake, app.first.get(kind, ()))
    return Pages(
        intake,
        interval=interval,
        title=app.title,
        views=app.views,
        folder=header.header.title,
        writers=app.writers,
        description_templates=app.description_templates,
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


def _batch_read(model: type[BaseModel], specs: Sequence[WorkflowSpec[Any, Any]]) -> str:
    """
    What a row source reads of a batch as ``model``, for a person, such as
    ``a batch of I(Q) with the columns run and role``.
    """
    said = 'a batch'
    columns = columns_read(model)
    if len(columns) < len(model.model_fields):
        given = [s.title for s in specs if can_read(model, s, columns)]
        said += f' of {" or ".join(given) or "no workflow bound"}'
    if columns:
        named = ', '.join(columns[:-1])
        both = f'{named} and {columns[-1]}' if named else columns[0]
        said += f' with the column{"s" * (len(columns) > 1)} {both}'
    return said
