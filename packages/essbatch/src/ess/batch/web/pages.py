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
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.apps.client import Client
from ess.apps.fields import Fields
from ess.apps.listing import Listing
from ess.apps.records import Record, Status
from ess.apps.writers import SCIPP_HDF5
from ess.spec import WorkflowSpec, field_types

from ..app import App, Bound, create_first
from ..definition import FolderDefinitions
from ..export import (
    ExportMethod,
    create_export,
    export_method,
    export_methods,
    is_export_spec,
)
from ..intake import Intake
from ..manager import BatchManager
from ..reduction import Batch, record_name
from ..source import FilesTable, Range, RowSource, can_fill, can_read, columns_read
from ..state import RowStatus
from ..table import plain_outputs, read_table
from ..workflow_map import (
    Param,
    batch_choices,
    readable,
    spec_links,
    workflow_columns,
    workflow_map,
    workspace_map,
)
from ..workspaces import WorkspaceHeader
from . import forms, view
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
    ExportChoice,
    Made,
    Network,
    NewBatch,
    Notice,
    Placeholder,
    SourceChoice,
    SourceRows,
    SpecChoice,
    UnmetNeed,
)
from .page import Page
from .placement import in_list_order, placed_under
from .tempfiles import read_file

if TYPE_CHECKING:
    import pandas as pd

    from ess.apps.plotting import View
    from ess.apps.scicat import Catalogue
    from ess.apps.writers import Person, Writer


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
        The title of the application, shown in the browser tab.
    views:
        The views of results (:class:`~ess.apps.plotting.View`), by spec name.
        The first is the default.
    workspace:
        The title of the workspace, shown in the header and the browser tab.
    writers:
        The writers by which a page downloads results, by spec name, in
        addition to :data:`~ess.apps.writers.SCIPP_HDF5` (:meth:`downloads`).
    catalogue:
        The catalogue of the proposal. With it, "+ Export" offers SciCat, and
        an export batch made there has the principal investigator of the
        proposal as owner and contact, read from the catalogue once, here.
    summaries:
        The summary line of a batch of a spec, from its batch table, by spec
        name (:attr:`~ess.batch.App.summaries`).

    Attributes
    ----------
    lock:
        The reentrant lock of every request, step of Follow and count. Once
        the pages are closed (:meth:`close`), taking it raises
        :class:`~.errors.Rejected`, so every later request is rejected.
    last_step:
        The outcome of the last step of Follow on each batch, for its page.
    proposal:
        The proposal of the workspace, ``None`` for a local workspace.
    """

    def __init__(
        self,
        intake: Intake,
        *,
        interval: float = 5.0,
        title: str = '',
        views: Mapping[str, Sequence[View]] | None = None,
        workspace: str = '',
        writers: Mapping[str, Sequence[Writer]] | None = None,
        catalogue: Catalogue | None = None,
        summaries: Mapping[str, Callable[[pd.DataFrame], str]] | None = None,
    ) -> None:
        self.intake = intake
        self._summaries = {} if summaries is None else summaries
        self._writers = {} if writers is None else writers
        proposal = intake.manager.client.proposal
        self.proposal = None if proposal == _NO_PROPOSAL else proposal
        self.has_catalogue = catalogue is not None
        self.contact: Person | None = None
        if catalogue is not None:
            from ess.apps.scicat import principal_investigator  # needs the extra scicat

            self.contact = principal_investigator(catalogue, proposal)
        self.interval = interval
        self.title = title
        self.views = {} if views is None else views
        self.workspace = workspace
        self.lock = _Lock()
        self._listing = SafeListing(intake.manager.client, origin=self._origin())
        self.last_step = LastStep(intake, interval)
        self._pages: dict[str, Page] = {}
        # The position in the record feed at the last count, and the rows of
        # each batch then that a later count may reuse (:meth:`_rows`).
        self._feed = 0
        self._counted: dict[str, _Rows] = {}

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
        The label of the only batch that follows, else of the first batch of
        the list (:meth:`batches`); ``None`` in a workspace without a batch.
        """
        with self.lock:
            if len(self.intake.following) == 1:
                return self.intake.following[0]
            rows = self.batches().rows
            return rows[0].label if rows else None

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
        """
        The batches, in the order in which the Batches view of each page lists
        them (:func:`~.placement.in_list_order`): among those placed under one
        batch, the export batches first.
        """
        with self.lock:
            headers = self.intake.manager.headers()
            specs = {label: self._spec(label) for label in headers}
            exports = {
                label: None if spec is None else export_method(spec)
                for label, spec in specs.items()
            }
            first = sorted(headers, key=lambda label: exports[label] is None)
            made = {label: self._made_from(label) for label in first}
            placed = placed_under(
                {
                    label: list(m.get('upstream', {}).values())
                    for label, m in made.items()
                }
            )
            rows = [
                BatchRow(
                    label=label,
                    title=headers[label].title,
                    description=headers[label].description,
                    follows=label in self.intake.following,
                    spec='' if (spec := specs[label]) is None else spec.name,
                    workflow='' if spec is None else spec.title,
                    proposal=self._proposal(made[label].get('row_source')),
                    placed_under=placed[label],
                    export=exports[label],
                    **made[label],
                )
                for label in in_list_order(placed)
            ]
            return Batches(
                application=self.title,
                workspace=self.workspace,
                proposal=self.proposal,
                rows=rows,
            )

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

    def _spec(self, label: str) -> WorkflowSpec[Any, Any] | None:
        """The spec of the batch ``label``; ``None`` if it cannot be loaded."""
        try:
            return self.intake.manager.batch(label).spec
        except (ValueError, OSError):  # the page of the batch shows why
            return None

    @cached_property
    def _specs(self) -> list[WorkflowSpec[Any, Any]]:
        """The specs bound, except the export specs."""
        return [s for s in self.intake.manager.specs() if not is_export_spec(s)]

    @cached_property
    def _spec_links(self) -> list[tuple[str, str]]:
        """``spec_links`` of ``_specs``."""
        return spec_links(self._specs)

    @cached_property
    def _fitting(self) -> dict[str, list[str]]:
        """The row sources that can fill each of :attr:`_specs`, by spec name."""
        sources = self.intake.sources
        return {
            spec.name: [n for n, source in sources.items() if can_fill(source, spec)]
            for spec in self._specs
        }

    def network(self, batches: Sequence[BatchRow]) -> Network:
        """
        The columns of the specs bound, with ``batches`` as :meth:`batches`
        lists them: as ``essbatch map`` places them
        (:func:`~ess.batch.workflow_map.workflow_columns`), and the export
        specs in the column after them.
        """
        with self.lock:
            column = workflow_columns(
                [s.name for s in self._specs],
                {b.label: b.spec for b in batches if b.spec},
                {b.label: b.upstream for b in batches},
                self._spec_links,
            )
            exports = 1 + max(column.values(), default=-1)
            specs = self.intake.manager.specs()
            bound = any(is_export_spec(s) for s in specs)
            return Network(
                columns={s.name: column.get(s.name, exports) for s in specs},
                export_column=exports if bound else None,
            )

    def export_methods(self, label: str) -> list[ExportChoice]:
        """
        The export methods that "+ Export" offers for the batch ``label``
        (:func:`~ess.batch.export.export_methods`), the catalogue only if the
        pages have one.
        """
        with self.lock:
            try:
                methods = export_methods(
                    self.intake, label, catalogue=self.has_catalogue
                )
            except (ValueError, OSError):  # the page of the batch shows why
                return []
            return [ExportChoice(method=m, title=_METHODS[m]) for m in methods]

    def export(self, label: str, method: ExportMethod) -> Made:
        """
        Make an export batch of the batch ``label`` by ``method``
        (:func:`~ess.batch.export.create_export`), with the principal
        investigator as owner and contact if the pages have a catalogue.

        Raises :class:`~.errors.NotFound` if no batch has ``label``, and
        :class:`~.errors.Rejected` if ``method`` is the catalogue and the
        pages have none, or the batch layer raises.
        """
        with self.lock:
            self.check(label)
            if method == 'catalogue' and not self.has_catalogue:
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
                )
            return Made(label=batch.label)

    def _proposal(self, name: str | None) -> str | None:
        """
        The proposal of the workspace if the row source ``name`` reads the
        files table; ``None`` otherwise, or if the workspace has none.
        """
        source = None if name is None else self.intake.sources.get(name)
        if source is None:
            return None
        reads_files = any(isinstance(r, FilesTable) for r in source.reads.values())
        return self.proposal if reads_files else None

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
        batch or its settings do not fit ``new.spec``
        (:meth:`~ess.batch.Batch.settings_unfit`), if the file, the manager,
        the :class:`Intake` or the source raises, or if the definitions cannot
        be written.
        """
        with self.lock, reject_on_error('The batch was not made'):
            manager = self.intake.manager
            settings = None
            if (other := new.settings_from) is not None:
                if other not in manager.headers():
                    raise ValueError(f'there is no batch {other} to start from')
                like = manager.batch(other)
                if why := like.settings_unfit(manager.spec_named(new.spec)):
                    raise ValueError(
                        f'a batch of {new.spec} cannot start with the settings of '
                        f'{manager.headers()[other].title}: {"; ".join(why)}'
                    )
                settings = like.settings
            rows = None
            if file is not None:
                name, content = file
                spec = manager.spec_named(new.spec)
                outputs = plain_outputs(spec)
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
        outputs of its records are cleared first. The files that an export
        batch to files exported are deleted. If it follows, it stops. A
        :class:`~.page.Page` of the batch handed out before raises
        :class:`~.errors.NotFound` from then on.

        Raises :class:`~.errors.NotFound` if no batch has the label, and
        :class:`~.errors.Rejected` if the manager raises, such as for a clear
        refused, or the definitions cannot be written.
        """
        with self.lock:
            self.check(label)
            manager = self.intake.manager
            title = manager.headers()[label].title
            spec = self._spec(label)
            method = None if spec is None else export_method(spec)
            with reject_on_error('The batch was not removed'):
                folder = manager.remove(label, clear=clear)
            self._pages.pop(label, None)
            self.last_step.forget(label)
            if folder is not None:
                notice = f'Removed {title} and the files it exported, in {folder}.'
            elif method == 'catalogue':
                notice = f'Removed {title}. The datasets it exported stay in SciCat.'
            else:
                cleared = ' and cleared its outputs' if clear else ''
                notice = f'Removed {title}{cleared}.'
            return Notice(notice=notice)

    def clear(self) -> Notice:
        """
        Clear the outputs of every record of the workspace
        (:meth:`~ess.batch.BatchManager.clear`).

        Raises :class:`~.errors.Rejected` if the manager raises.
        """
        with self.lock, reject_on_error('Nothing was cleared'):
            manager = self.intake.manager
            manager.clear()
            headers = manager.headers()
            left = [headers[label].title for label in manager.exports()]
        but = (
            f' Left the outputs of the export batches, which are what they '
            f'exported: {", ".join(left)}.'
            if left
            else ''
        )
        return Notice(
            notice=f'Cleared the outputs of every batch. Reduce computes them again.'
            f'{but}'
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
                    'A reduction or an export has not ended. Cancel it, or wait '
                    'until it ends.'
                )
            if pending:
                raise Rejected(
                    f'{pending} reductions or exports have not ended. Cancel them, '
                    'or wait until they end.'
                )
            self.lock.closed = True

    def counts(self) -> BatchCounts:
        """
        The number of rows of each batch by status, the summary line of each
        batch whose spec has one, the placeholders, and the unmet needs.

        The state of each batch is read as its page reads it
        (:meth:`~ess.batch.Batch.shown`), without asking its row source, and
        only if it may have changed since the last count (:meth:`_rows`). A
        batch that cannot be loaded, such as one whose batch table cannot be
        read, has its reason in ``failed``. An exception of a summary function
        propagates.
        """
        with self.lock:
            # The position comes first, so that no record that finishes
            # during the count is missed by the next one.
            self._feed = self.intake.manager.client.changes(after=self._feed).cursor
            read, failed = self.intake.manager.read_each(
                lambda batch: (self._rows(batch), batch.spec, batch.table())
            )
            self._counted = {
                label: rows for label, (rows, _, _) in read.items() if rows.reusable
            }
            summaries = self._summaries
            # A summary is computed outside read_each, which would take its
            # ValueError for a batch that cannot be loaded.
            return BatchCounts(
                rows={label: rows.by_status for label, (rows, _, _) in read.items()},
                failed=failed,
                summaries={
                    label: summaries[spec.name](table)
                    for label, (_, spec, table) in read.items()
                    if spec.name in summaries
                },
                placeholders=self._placeholders(
                    {
                        label: (spec, table.columns)
                        for label, (_, spec, table) in read.items()
                        if not is_export_spec(spec)
                    }
                ),
                unmet=self._unmet(
                    {
                        label: (spec, rows.result_readable)
                        for label, (rows, spec, _) in read.items()
                    }
                ),
            )

    def _rows(self, batch: Batch) -> _Rows:
        """
        The rows of ``batch`` by status, those of the last count if
        ``_Rows.at`` is unchanged and that count is reusable. Why these are
        all it depends on: ``README.md``, "How the browser learns of changes".
        """
        at = (batch, batch.revision, self._feed, self._listing.revision)
        kept = self._counted.get(batch.label)
        if kept is not None and kept.at == at:
            return kept
        states, problems = batch.shown()
        return _Rows(
            at=at,
            by_status=dict(Counter(s.status for s in states.values())),
            result_readable=any(s.result_readable for s in states.values()),
            # A problem may be a file that has not arrived. The listing
            # revision sees it only once the files are listed again, and
            # nothing lists them again while only the counts are polled.
            reusable=not problems and not any(s.problems for s in states.values()),
        )

    def _unmet(
        self, read: Mapping[str, tuple[WorkflowSpec[Any, Any], bool]]
    ) -> dict[str, list[UnmetNeed]]:
        """
        The unmet needs of each spec that has one, by spec name
        (:attr:`~ess.batch.workflow_map.WorkflowNode.unmet`), of the batches
        of ``read`` (:func:`~ess.batch.workflow_map.workspace_map`).
        """
        titles = {spec.name: spec.title for spec in self._specs}
        return {
            node.name: [
                UnmetNeed(
                    params=[p.title for p in u.params],
                    givers=[titles[g] for g in u.givers],
                    batches=u.batches,
                )
                for u in node.unmet
            ]
            for node in workspace_map(self.intake, read).nodes
            if node.unmet
        }

    def _placeholders(
        self, batches: Mapping[str, tuple[WorkflowSpec[Any, Any], Collection[str]]]
    ) -> list[Placeholder]:
        """
        The placeholders (:class:`~.models.Placeholder`) of ``batches``, which
        holds the spec and the columns of the batch table of each batch that
        is no export batch, by label.
        """
        sources = self.intake.sources
        fitting_any = {n for names in self._fitting.values() for n in names}
        readable_by = readable({n: sources[n] for n in fitting_any}, batches)
        read_by: dict[str, set[str]] = {
            spec.name: set() for spec, _ in batches.values()
        }
        for label, (spec, _) in batches.items():
            with suppress(ValueError):  # the page of the batch shows why
                read_by[spec.name].update(self.intake.upstream(label).values())
        found: dict[tuple[str, str | None], Placeholder] = {}
        for spec in self._specs:
            fitting = self._fitting[spec.name]
            places: list[tuple[str | None, str, str | None]] = [
                (label, name, read)
                for name in fitting
                for read, labels in readable_by[name].items()
                for label in labels
                if label not in read_by.get(spec.name, ())
            ]
            if not places and spec.name not in read_by:
                roots = [n for n in fitting if not sources[n].batches_read]
                places = [(None, name, None) for name in roots[:1]]
            for after, name, read in places:
                found.setdefault(
                    (spec.name, after),
                    Placeholder(
                        spec=spec.name,
                        workflow=spec.title,
                        after=after,
                        source=name,
                        read=read,
                    ),
                )
        return list(found.values())


@dataclass(frozen=True, slots=True)
class _Rows:
    """The rows of a batch by status, as :meth:`Pages._rows` counted them."""

    at: tuple[Batch, int, int, int]
    """The batch, its revision, the position in the record feed, and the
    revision of the listing of the files."""
    by_status: dict[RowStatus, int]
    result_readable: bool
    """Whether the result of a row may be read by a reference."""
    reusable: bool
    """Whether a later count may return this one: no row and not the settings
    had a problem."""


_METHODS: dict[ExportMethod, str] = {
    'files': 'Files on the server',
    'catalogue': 'SciCat',
}
"""The title of each export method in the menu "+ Export"."""


def pages_of(
    app: App,
    client: Client,
    definitions: FolderDefinitions,
    header: WorkspaceHeader,
    bound: Bound,
    *,
    interval: float = 5.0,
    settings: Mapping[str, Mapping[str, Any]] | None = None,
) -> Pages:
    """
    The pages of the batches of a workspace that was opened with
    ``bound.bindings``, of ``app``.

    If the workspace has no batch, such as after a person removed the last one,
    it gets the first batches of ``app`` for its file source
    (:attr:`~ess.batch.App.first`).

    Parameters
    ----------
    interval:
        The seconds between two steps of Follow.
    settings:
        The settings that a new batch starts with, by spec name.
    """
    manager = BatchManager(
        client,
        definitions=definitions,
        settings=settings,
        staged=app.staged,
        exports=bound.exports,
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
        workspace=header.header.title,
        writers=app.writers,
        catalogue=None if bound.catalogue is None else bound.catalogue(client.proposal),
        summaries=app.summaries,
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
