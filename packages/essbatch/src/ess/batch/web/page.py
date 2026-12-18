# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The page of one batch, without HTTP: :class:`Page`.

This module imports neither ``fastapi`` nor ``starlette``, so that another
view of a batch can call the same actions and render the same
:class:`~.models.State`.

A :class:`Page` holds the settings draft (:class:`~.draft.Draft`), the submit
errors of the last reduction, and its revision. It reads everything else from
:class:`~.pages.Pages` and the batch layer. An action is a method decorated
with ``_action``: it holds the lock of all pages, increments the revision, and
returns the state. An action that changes rows builds a new batch table and
passes it to :meth:`~ess.batch.Batch.set_table`.

While the settings form holds a change, the page rejects a reduction, the
download of the settings, and a change of which parameters are columns,
including "Load table". A reduction would use settings other than those
shown, and a change of the parameter columns rebuilds the form, which would
drop the change. Only Apply and "Make this a setting" change the batch's
settings while a page is open. The draft does not see an assignment of
``batch.settings`` by other code, and the next Apply writes the draft over it.

If a reduction raises :class:`~ess.apps.errors.SubmitError`, the errors that a
cell or a setting can show stay in the state, and the others make up the
message of the :class:`~.errors.Rejected`. An error in the state stays until
its cell is edited, Apply (for an error at a setting), or a reduction
succeeds. The state of
the batch shows most invalid cells already, as problems of their rows. Only a
submission finds a reference to a record that the workspace does not know, or
to an output whose type does not fit the cell.

How the browser polls the state: ``README.md`` in this folder.
"""

from __future__ import annotations

import functools
import io
import uuid
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any, NamedTuple

import pandas as pd
from pydantic import BaseModel

from ess.apps.errors import FieldError, SubmitError, error_text
from ess.apps.fields import UNSET, Field, Fields
from ess.apps.plotting import RecordOutputs, Values, View, evaluate
from ess.apps.records import Status
from ess.apps.texts import PlainValue, column
from ess.spec import WorkflowSpec

from .. import frames, lineage, plots
from ..export import (
    by_writer,
    export_method,
    export_table,
    is_export_spec,
    not_cleared,
)
from ..intake import Intake
from ..plots import Shown
from ..reduction import Batch
from ..source import NoNotes
from ..state import RowState, to_reduce
from ..table import (
    KEY,
    NAME,
    as_request,
    cell_of,
    cell_text,
    distinct_row_names,
    plain_outputs,
    plain_value,
    read_table,
    row_names,
    write_table,
)
from ..templates import checked_settings, load_template, settings_text
from . import forms, view
from .draft import Draft
from .errors import (
    Rejected,
    reject_on_error,
    reject_on_write_error,
    request_error_text,
)
from .models import (
    Cell,
    CellEdit,
    Column,
    Download,
    Edit,
    HeaderEdit,
    HeaderShown,
    MakeSetting,
    Plot,
    Reduce,
    Row,
    RowDetail,
    ShownCell,
    ShownColumn,
    SourceRows,
    State,
    Value,
)
from .tempfiles import named_file, read_file

if TYPE_CHECKING:
    from .pages import Pages


_ENDED = (Status.FAILED, Status.CANCELLED)
_DRAWN = 12
"""How many results the plot shows when no row is selected."""


class _Texts(NamedTuple):
    """What a cell shows, and its full label for the tooltip."""

    text: str
    full_text: str


_NO_TEXT = _Texts('', '')


def _rows(n: int) -> str:
    return f'{n} row{"s" * (n != 1)}'


def _shown_cell(
    linked: Sequence[tuple[str, Any]], one: Callable[[str, Any], ShownCell]
) -> ShownCell:
    """
    The cell of a column shown from the rows ``linked``, the key and the cell
    of each (:class:`~ess.batch.lineage.LinkedValues`); ``one`` makes the cell
    of a single row::

        []                                       # empty
        [('1', 'good')]                          # one('1', 'good')
        [('1', 'good'), ('2', 'good')]           # good
        [('1', 'good'), ('2', 'bad'), ('3', 'good')]   # good (2), bad (1)

    The cell of several rows has the cell of each row as its full text.
    """
    if not linked:
        return ShownCell()
    if len(linked) == 1:
        return one(*linked[0])
    texts = [cell_text(cell) for _, cell in linked]
    counted = Counter(texts)
    if len(counted) == 1:
        text = texts[0]
    else:
        text = ', '.join(f'{t or "empty"} ({n})' for t, n in counted.most_common())
    full = '\n'.join(
        f'{key}: {t or "empty"}' for (key, _), t in zip(linked, texts, strict=True)
    )
    return ShownCell(text=text, full_text=full)


def _notes_model(intake: Intake, label: str) -> type[BaseModel]:
    """The notes of the registered row source of the batch ``label``, else none."""
    try:
        name = intake.row_source(label)
    except ValueError:  # the page shows why source.json cannot be read
        return NoNotes
    source = intake.sources.get(name) if name is not None else None
    return NoNotes if source is None else source.notes


def _note_cell(field: Field | None, cell: Any) -> Cell:
    """The cell of a note that holds ``cell``, edited by ``field`` if any."""
    value = None if field is None else forms.note_cell(field, cell)
    shown = cell if value is None else value
    text = '' if shown is None else str(shown)
    return Cell(value=value, text=text, full_text=text)


def _outputs_view(spec: WorkflowSpec[Any, Any]) -> View:
    """
    The view of the results of a spec without views: the plain outputs that a
    result has, lists included, such as the files that an export wrote.
    """
    fields = spec.outputs.model_fields
    names = plain_outputs(spec, lists=True)

    def outputs(given: RecordOutputs) -> Values:
        values = {fields[n].title or n: getattr(given, n) for n in names}
        return Values({t: plain_value(v) for t, v in values.items() if v is not None})

    return View(title='Outputs', function=outputs, returns=Values)


def _locked[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    @functools.wraps(method)
    def locked(*args: P.args, **kwargs: P.kwargs) -> T:
        with args[0]._held():  # type: ignore[attr-defined]
            return method(*args, **kwargs)

    return locked


def _action[**P](method: Callable[P, str | None]) -> Callable[P, State]:
    """
    Make ``method`` an action: it increments the revision and returns the
    state, with the notice that ``method`` returns.
    """

    @functools.wraps(method)
    def action(*args: P.args, **kwargs: P.kwargs) -> State:
        page: Page = args[0]  # type: ignore[assignment]
        with page._held():
            try:
                with reject_on_write_error():
                    notice = method(*args, **kwargs)
            finally:
                page._new_revision()
            return page.state(notice=notice or '')

    return action


class Page:
    """
    The page of one batch for one person, without HTTP.

    Parameters
    ----------
    pages:
        What the pages of all batches share.
    label:
        The label of the batch.
    """

    def __init__(self, pages: Pages, label: str) -> None:
        self.pages = pages
        self.label = label
        pages.list_again()
        self._columns: tuple[str, ...] | None = None
        # The revision of the batch that the notes were fit to.
        self._fitted: int | None = None
        self._note_dtypes: dict[str, str] = {}
        self._note_columns: list[Column] = []
        self._note_fields: dict[str, Field] = {}
        self._note_titles: dict[str, str] = {}
        self._fit()
        # The errors of the last failed submission that a cell or setting shows.
        self._submit_errors: list[FieldError] = []
        # The plain outputs of each completed record, read once, by record
        # ID: a record does not change once completed.
        self._outputs: dict[str, dict[str, PlainValue]] = {}
        # The columns shown from batches read; a batch's source and the
        # batches it reads do not change.
        self._homes = lineage.homes(pages.intake, label)
        self.revision = 1
        self.start = uuid.uuid4().hex[:8]
        # What :meth:`_live` and :meth:`_home_revisions` returned at the last
        # change of the revision.
        self._seen = self._live()
        self._seen_homes = self._home_revisions()

    @property
    def batch(self) -> Batch:
        """The batch, from the manager at each use."""
        return self.pages.intake.manager.batch(self.label)

    @property
    def lock(self) -> AbstractContextManager[object]:
        """The lock of all pages."""
        return self.pages.lock

    @contextmanager
    def _held(self) -> Iterator[None]:
        """
        Hold the lock of all pages, with the forms fit to the parameter
        columns of the batch.

        Raises :class:`~.errors.NotFound` if the batch was removed since the
        page was handed out, such as by a request that ran between the check
        of the label in :meth:`Pages.page <.pages.Pages.page>` and this one.
        """
        with self.lock:
            self.pages.check(self.label)
            self._fit()
            yield

    def _fit(self) -> None:
        """
        Rebuild the cell fields and the settings form if the parameter columns
        changed, such as by "Load table", and the note fields if the note
        columns changed. The form then shows the batch's settings.
        """
        batch = self.batch
        if batch.parameter_columns != self._columns:
            self._columns = batch.parameter_columns
            self._cells = Fields(
                batch.spec.params, self.pages.listing, fields=batch.parameter_columns
            )
            self.draft = Draft(batch, self.pages.listing)
            self._titles = view.titles(batch.spec.params)
        if batch.revision == self._fitted:
            return
        self._fitted = batch.revision
        notes = {
            n: str(dtype)
            for n, dtype in batch.table().dtypes.items()
            if n not in batch.parameter_columns and n != NAME
        }
        if notes != self._note_dtypes:
            self._note_dtypes = notes
            self._note_columns, self._note_fields = view.notes(
                notes, _notes_model(self.pages.intake, self.label), self.pages.listing
            )
            self._note_titles = {c.name: c.title for c in self._note_columns}

    def _follows(self) -> bool:
        """Whether this batch follows."""
        return self.label in self.pages.intake.following

    # Reading

    def _live(self) -> tuple[object, ...]:
        """
        A value per thing the page shows that can change without an action of
        this page: a revision counter, or the value itself.
        """
        pages = self.pages
        return (
            self.batch.revision,
            pages.listing.cursor,
            pages.listing.revision,
            pages.intake.manager.revision,
            pages.intake.following,
            pages.last_step.token(self.label),
        )

    def _home_revisions(self) -> tuple[int | None, ...]:
        """
        The revision of each home of a column shown, ``None`` for one that
        cannot be loaded. A change of a home changes no file that the page
        lists, so it is apart from :meth:`_live`.
        """
        homes = sorted({home for _, home in self._homes.values()})
        return tuple(map(self._revision_of, homes))

    def _revision_of(self, label: str) -> int | None:
        """The revision of the batch ``label``, ``None`` if it cannot be loaded."""
        try:
            return self.pages.intake.manager.batch(label).revision
        except (KeyError, ValueError):
            return None

    def _changed(self) -> tuple[bool, bool]:
        """Whether :meth:`_live`, and whether a home, changed since the revision."""
        return self._live() != self._seen, self._home_revisions() != self._seen_homes

    def _new_revision(self) -> None:
        self.revision += 1
        self._seen = self._live()
        self._seen_homes = self._home_revisions()

    def _list_again(self) -> None:
        """List the files again and refresh the pickers of the cells and the form."""
        self.pages.list_again()
        self.draft.refresh(self.pages.listing)
        self._cells.refresh(self.pages.listing)
        for field in self._note_fields.values():
            field.refresh(self.pages.listing)

    def _show_settings(self) -> None:
        """Show the batch's settings in the form, which then holds no change."""
        self.draft.reset(self.batch.settings, self.pages.listing)

    def _states(
        self, keys: Sequence[str] | None = None
    ) -> tuple[dict[str, RowState], tuple[FieldError, ...]]:
        """The state of the rows ``keys``, or of all rows."""
        return self.batch.shown(keys)

    @_locked
    def poll(self, after: int, start: str = '') -> State | None:
        """The state, or ``None`` if it is still that of revision ``after``."""
        # The feed catches a record that ended after the last listing but
        # before ``_seen`` was read: ``_live`` holds the new value already, and
        # the listing lacks the record.
        changes = self.batch.client.changes(after=self.pages.listing.cursor)
        # A table changed by another caller may name files that the listing lacks.
        live, home = self._changed()
        if changes.records or live:
            self._list_again()
            self._new_revision()
        elif home:
            self._new_revision()
        if after == self.revision and start == self.start:
            return None
        return self.state()

    def _table(self, keys: Iterable[str] = ()) -> pd.DataFrame:
        """A copy of the batch table. Raises ``Rejected`` if a key has no row."""
        table = self.batch.table()
        for key in keys:
            if key not in table.index:
                raise Rejected(f'There is no row {key}.')
        return table

    def _set_table(self, table: pd.DataFrame) -> None:
        """Set the batch table. Raises ``Rejected`` if the batch rejects it."""
        try:
            self.batch.set_table(table)
        except ValueError as error:
            raise Rejected(f'{request_error_text(error)}.') from None

    @_locked
    def state(self, notice: str = '') -> State:
        """Everything the page shows except a row's details and the plot."""
        batch = self.batch
        columns = batch.parameter_columns
        states, unusable = self._states()
        unsubmitted = self.pages.last_step.unsubmitted(self.label, states)
        failures = self._failures(states)
        table = batch.table()
        requested = batch.cells()
        named = row_names(table)
        distinct = distinct_row_names(table)
        titles = self._titles
        outputs = self._output_columns(
            [n for n in plain_outputs(batch.spec) if n not in {*table.columns, NAME}],
            states,
        )
        batches = self.pages.titles()
        # An empty cell is shown empty, not as the setting or default that the
        # request uses.
        given = {
            key: {c: v for c, v in requested[key].items() if c in states[key].overrides}
            for key in requested
        }
        # A default of None shows as an empty cell, not as "none".
        defaults = as_request(
            batch.spec.params,
            {c: cell_of(v) for c, v in batch.empty().items() if v is not None},
        )
        shown, shown_defaults = self._shown(given, defaults)
        linked_columns, linked = self._linked_cells()
        rows = [
            self._row(
                key,
                cells,
                given[key],
                shown[key],
                named[key],
                distinct[key],
                states[key],
                unsubmitted.get(key, ''),
                failures,
                lambda label: batches.get(label, label),
                {n: texts[key] for n, (_, texts) in outputs.items() if key in texts},
                {n: cells.get(key, ShownCell()) for n, cells in linked.items()},
            )
            for key, cells in table.to_dict('index').items()
        ]
        missing = self.draft.params_and_missing()[1]
        # What the form asks for at or inside a field says more than an error
        # there, such as "a required parameter, not given".
        asked = {e.loc[:n] for e in missing for n in range(1, len(e.loc) + 1)}
        # An error of the batch's settings is marked at its field only while
        # the form shows the invalid value.
        applied = self.draft.at_applied(e for e in unusable if e.loc not in asked)
        problem = view.settings_problem([*missing, *applied], self.draft.unfit, titles)
        unapplied = self.draft.unapplied()
        marks = (
            self.draft.at_applied(
                e
                for e in (*unusable, *self._submit_errors)
                if not e.request_key and e.loc not in asked
            )
            + self.draft.at_refused()
        )
        header = self.pages.intake.manager.headers()[self.label]
        listed = self.pages.batches().rows
        return State(
            revision=self.revision,
            start=self.start,
            batches=listed,
            network=self.pages.network(listed),
            label=self.label,
            title=header.title,
            header=HeaderShown(
                workflow=batch.spec.title,
                spec=batch.spec.name,
                description=header.description,
                settings_fit=[
                    spec.name
                    for spec in self.pages.intake.manager.specs()
                    if not batch.settings_unfit(spec)
                ],
            ),
            application=self.pages.title,
            workspace=self.pages.workspace,
            proposal=self.pages.proposal,
            notes=self._note_columns,
            columns=[
                Column(
                    name=c,
                    title=titles[c],
                    description=batch.spec.params.model_fields[c].description,
                    editor=forms.editor(self._cells.fields[c]),
                    from_source=c in batch.source_columns,
                    default=shown_defaults.get(c, _NO_TEXT).text,
                    default_full_text=shown_defaults.get(c, _NO_TEXT).full_text,
                )
                for c in columns
                # The column Name shows the parameter that the row source of an
                # export spec fills.
                if c != NAME or export_method(batch.spec) is None
            ],
            output_columns=[
                Column(
                    name=n,
                    title=title,
                    description=batch.spec.outputs.model_fields[n].description,
                )
                for n, (title, _) in outputs.items()
            ],
            shown=linked_columns,
            rows=rows,
            counts=view.counts(states),
            action=view.action(
                states, unapplied or problem, unapplied, view.verb(batch.spec)
            ),
            settings=forms.tree(
                self.draft.fields,
                marks,
                columns,
                self.pages.givers(batch.spec.name),
            ),
            settings_problem=problem,
            settings_unapplied=unapplied is not None,
            may_be_columns=[
                n for n in forms.edited(self.draft.fields) if n not in columns
            ],
            submit_errors=[
                view.submit_problem(e, named, titles) for e in self._submit_errors
            ],
            follow=self.pages.last_step.shown(self.label),
            files_problem=self.pages.listing.failure,
            export_methods=self.pages.export_methods(self.label),
            downloads=[
                Download(name=w.name, title=w.title, description=w.description)
                for w in self.pages.downloads(batch.spec)
            ],
            views=[v.title for v in self._views()],
            notice=notice,
        )

    def _output_columns(
        self, names: Sequence[str], states: Mapping[str, RowState]
    ) -> dict[str, tuple[str, dict[str, str]]]:
        """
        The title of the column of each plain output ``names``, with the unit
        that its values share, and the text of each row that has a value, by
        key (:func:`~ess.apps.texts.column`).
        """
        if not names:
            return {}
        fields = self.batch.spec.outputs.model_fields
        values = {key: self._output_values(state) for key, state in states.items()}
        columns = {}
        for n in names:
            keys = [key for key, given in values.items() if n in given]
            title, texts = column(
                fields[n].title or n, [values[key][n] for key in keys]
            )
            columns[n] = (title, dict(zip(keys, texts, strict=True)))
        return columns

    def _output_values(self, state: RowState) -> dict[str, PlainValue]:
        """
        The plain outputs (:func:`~..table.plain_outputs`) of the result of a
        row, by name; none unless the result completed and is not cleared.
        """
        record = state.record
        if (
            record is None
            or state.record_status is not Status.COMPLETED
            or state.cleared
        ):
            return {}
        if record.id not in self._outputs:
            names = plain_outputs(self.batch.spec)
            self._outputs[record.id] = (
                frames.output_values(self.batch.client, record, names) if names else {}
            )
        return self._outputs[record.id]

    def _failures(self, states: Mapping[str, RowState]) -> dict[str, str]:
        ended = [
            s.record
            for s in states.values()
            if s.record is not None and s.record_status in _ENDED
        ]
        reasons = self.batch.client.failure(ended)
        return {r.id: view.failure(why) for r, why in zip(ended, reasons, strict=True)}

    def _cell_text(self, name: str, cell: Any) -> str:
        """What a cell of the column ``name`` that holds ``cell`` shows."""
        listing = self.pages.listing
        return view.cell_text(listing, self.batch.spec.params, name, cell)

    def _shown(
        self, given: Mapping[str, Mapping[str, Any]], defaults: Mapping[str, Any]
    ) -> tuple[dict[str, dict[str, _Texts]], dict[str, _Texts]]:
        """
        The texts of each cell of ``given``, by row and column, and of the
        value of an empty cell of each column of ``defaults``.
        """
        listing = self.pages.listing
        fields = self.batch.spec.params.model_fields
        shown: dict[str, dict[str, _Texts]] = {key: {} for key in given}
        shown_defaults: dict[str, _Texts] = {}
        for c in self.batch.parameter_columns:
            keys = [key for key, cells in given.items() if c in cells]
            values = [given[k][c] for k in keys]
            if c in defaults:
                values.append(defaults[c])
            texts = [
                _Texts(text, listing.text(value))
                for value, text in zip(
                    values, listing.column_texts(values, fields[c]), strict=True
                )
            ]
            if c in defaults:
                shown_defaults[c] = texts.pop()
            for key, text in zip(keys, texts, strict=True):
                shown[key][c] = text
        return shown, shown_defaults

    def _row(
        self,
        key: str,
        cells: Mapping[str, Any],
        given: Mapping[str, Any],
        shown: Mapping[str, _Texts],
        name: str,
        distinct_name: str,
        state: RowState,
        unsubmitted: str,
        failures: Mapping[str, str],
        title: Callable[[str], str],
        outputs: Mapping[str, str],
        linked: Mapping[str, ShownCell],
    ) -> Row:
        titles = self._titles
        problems = view.problems(key, (*state.problems, *self._submit_errors), titles)
        record = state.record
        failure = '' if record is None else failures.get(record.id, '')
        reason, changed = view.reason(
            state, problems, unsubmitted, failure, titles, view.verb(self.batch.spec)
        )
        return Row(
            key=key,
            name=name,
            distinct_name=distinct_name,
            status=state.status,
            reason=reason,
            changed=changed,
            record=None if record is None else record.id,
            result=view.result(state),
            newer=frames.newer_text(state, title),
            outputs=dict(outputs),
            shown=dict(linked),
            cells={
                **{
                    c.name: _note_cell(self._note_fields.get(c.name), cells[c.name])
                    for c in self._note_columns
                },
                **{
                    c: Cell(
                        value=forms.cell(self._cells.fields[c], given.get(c, UNSET)),
                        text=shown.get(c, _NO_TEXT).text,
                        full_text=shown.get(c, _NO_TEXT).full_text,
                        problem=problems.get(c),
                        outputs=view.outputs(given.get(c, UNSET)),
                    )
                    for c in self.batch.parameter_columns
                },
            },
        )

    def _linked_cells(
        self,
    ) -> tuple[list[ShownColumn], dict[str, dict[str, ShownCell]]]:
        """
        The columns shown from batches read
        (:func:`~ess.batch.lineage.linked_values`), and by column the cell of
        each row that links to a row, by key.
        """
        manager = self.pages.intake.manager
        found = lineage.linked_values(manager, self.label, self._homes)
        titles = self.pages.titles()
        made = [self._linked_column(n, values, titles) for n, values in found.items()]
        return [c for c, _ in made], {c.name: cells for c, cells in made}

    def _linked_column(
        self, name: str, values: lineage.LinkedValues, titles: Mapping[str, str]
    ) -> tuple[ShownColumn, dict[str, ShownCell]]:
        """
        The column ``name`` shown from its home ``values.label``, with the
        title, description and editor of its note there, and its cells by key.
        """
        note, field = self._home_note(values) or (None, None)
        edited = note is not None and note.editor is not None

        def one(key: str, cell: Any) -> ShownCell:
            shown = _note_cell(field, cell).model_dump()
            return ShownCell(**shown, home=key if edited else None)

        column = ShownColumn(
            name=name,
            title=values.column if note is None else note.title,
            description=None if note is None else note.description,
            editor=None if note is None else note.editor,
            home=values.label,
            home_title=titles.get(values.label, values.label),
            home_column=values.column,
        )
        cells = {key: _shown_cell(rows, one) for key, rows in values.rows.items()}
        return column, cells

    def _home_note(
        self, values: lineage.LinkedValues
    ) -> tuple[Column, Field | None] | None:
        """
        The column of the note of the home that ``values`` holds, as the page of
        the home shows it, and the field that edits its cells; ``None`` if the
        column is no note there or the home cannot be loaded.
        """
        if values.dtype is None:
            return None
        try:
            home = self.pages.intake.manager.batch(values.label)
        except (KeyError, ValueError):
            return None
        if values.column in home.parameter_columns or values.column == NAME:
            return None
        model = _notes_model(self.pages.intake, values.label)
        (column,), fields = view.notes(
            {values.column: values.dtype}, model, self.pages.listing
        )
        return column, fields.get(values.column)

    def _placed(self, error: FieldError, keys: Iterable[str]) -> bool:
        """Whether a cell of a row of ``keys``, or a setting, can show ``error``."""
        if not error.loc:
            return False
        if error.request_key is None:
            return str(error.loc[0]) in self.draft.fields.fields
        return (
            error.request_key in keys
            and str(error.loc[0]) in self.batch.parameter_columns
        )

    # The rows

    @_action
    def relist(self) -> str:
        """List the files again. No row changes."""
        self._list_again()
        return 'Listed the files again.'

    @_action
    def edit(self, edit: CellEdit) -> str:
        """Set one column of rows ``edit.keys`` to the value sent."""
        if edit.column in self._note_titles:
            fields, titles = self._note_fields, self._note_titles
        else:
            fields, titles = self._cells.fields, self._cells.titles
        value = view.read(fields, titles, edit)
        table = self._table(edit.keys)
        # As objects, so that the batch, not pandas, rejects an invalid cell.
        column = table[edit.column].astype(object)
        column.loc[edit.keys] = (
            None if value is UNSET or value is None else cell_of(value)
        )
        self._set_table(table.assign(**{edit.column: column}))
        self._forget(edit.keys, edit.column)
        if len(edit.keys) < 2:
            return ''
        return f'{titles[edit.column]} set on {_rows(len(edit.keys))}.'

    def _forget(self, keys: Sequence[str], column: str) -> None:
        """Drop the submit errors at ``column`` of the rows ``keys``."""
        self._submit_errors = [
            e
            for e in self._submit_errors
            if not (e.request_key in keys and e.loc and str(e.loc[0]) == column)
        ]

    @_action
    def remove(self, keys: Sequence[str]) -> str:
        """Remove rows from the table."""
        self._set_table(self._table(keys).drop(index=list(keys)))
        return f'Removed {_rows(len(keys))}.'

    @_action
    def add_empty_row(self, key: str) -> str:
        """Add an empty row with ``key``."""
        key = key.strip()
        if not key:
            raise Rejected('Give the new row a key.')
        table = self._table()
        self._set_table(table.reindex(pd.Index([*table.index, key], name=KEY)))
        return f'Added {key}: fill in its cells.'

    @_locked
    def available_rows(self) -> SourceRows:
        """
        The rows of the row source that the batch table lacks
        (:meth:`~ess.batch.Intake.available_rows`).

        Raises :class:`~.errors.Rejected` if the source raises.
        """
        with reject_on_error('The rows of the source cannot be listed'):
            given = self.pages.intake.available_rows(self.label)
        return view.listed(
            given,
            self.batch.source_columns,
            _notes_model(self.pages.intake, self.label),
        )

    @_action
    def add_rows(self, keys: Sequence[str]) -> str:
        """
        Add the rows ``keys`` of the row source, as the source makes them now
        (:meth:`~ess.batch.Intake.add_rows`).

        Raises :class:`~.errors.Rejected` if the ``Intake`` or the source
        raises.
        """
        with reject_on_error('No row was added'):
            self.pages.intake.add_rows(self.label, keys)
        # The rows may refer to files that the listing lacks.
        self._list_again()
        return f'Added {_rows(len(keys))}.'

    @_locked
    def changed_rows(self) -> SourceRows:
        """
        The rows of the batch table that the row source now makes with other
        cells (:meth:`~ess.batch.Intake.changed_rows`), with the titles of
        the columns changed in the column ``changed``.

        Raises :class:`~.errors.Rejected` if the source raises.
        """
        with reject_on_error('The rows of the source cannot be listed'):
            given = self.pages.intake.changed_rows(self.label)
        titles = {**self._note_titles, **self._titles}
        changed = given['changed'].map(
            lambda names: ', '.join(titles.get(n, n) for n in names.split(', '))
        )
        return view.listed(
            given.assign(changed=changed),
            self.batch.source_columns,
            _notes_model(self.pages.intake, self.label),
        )

    @_action
    def replace_rows(self, keys: Sequence[str]) -> str:
        """
        Set the cells of the rows ``keys`` at the columns that the row source
        makes, as it makes them now (:meth:`~ess.batch.Intake.add_rows` with
        ``replace``).

        Raises :class:`~.errors.Rejected` if the ``Intake`` or the source
        raises.
        """
        with reject_on_error():
            self.pages.intake.add_rows(self.label, keys, replace=True)
        self._list_again()
        return f'Replaced {_rows(len(keys))} from the source.'

    # Columns and settings

    @_locked
    def values(self, name: str) -> list[Value]:
        """
        The distinct values of the column ``name``, each with a row that has
        it, for "Make this a setting" (:meth:`~ess.batch.Batch.values`).
        """
        try:
            values = self.batch.values(name)
        except ValueError as error:
            raise Rejected(f'{request_error_text(error)}.') from None
        return [
            Value(key=key, text=self._cell_text(name, cell))
            for key, cell in values.items()
        ]

    def _settled(self) -> None:
        """
        Raise :class:`~.errors.Rejected` while the form holds a change, which
        a change of the parameter columns would drop.
        """
        if unapplied := self.draft.unapplied():
            raise Rejected(f'Nothing was changed: {unapplied.lower()} first.')

    def _reshape(self, name: str, change: Callable[[], None]) -> None:
        """
        Call ``change`` of the parameter columns at ``name``, then drop the
        submit errors at ``name``.
        """
        self._settled()
        try:
            change()
        except ValueError as error:
            raise Rejected(
                f'Nothing was changed: {request_error_text(error)}.'
            ) from None
        self._submit_errors = [
            e for e in self._submit_errors if not (e.loc and e.loc[0] == name)
        ]

    @_action
    def make_column(self, name: str) -> str:
        """
        Make the parameter ``name`` a column with empty cells
        (:meth:`~ess.batch.Batch.make_column`).
        """
        title = self._titles.get(name, name)
        self._reshape(name, lambda: self.batch.make_column(name))
        taken = 'the setting' if name in self.batch.settings else 'the default'
        return f'{title} is a column: a row takes {taken} until its cell is set.'

    @_action
    def make_setting(self, made: MakeSetting) -> str:
        """
        Make a column a setting, with the value of one row or of all rows
        (:meth:`~ess.batch.Batch.make_setting`).
        """
        title = self._titles.get(made.name, made.name)
        self._reshape(made.name, lambda: self.batch.make_setting(made.name, made.key))
        return f'{title} is a setting: one value for every row.'

    # Reducing

    @_action
    def reduce(self, request: Reduce) -> str:
        """Submit the rows asked for, all or none."""
        table = self._table(request.keys)
        verb = view.verb(self.batch.spec)
        if unapplied := self.draft.unapplied():
            raise Rejected(f'Nothing was {verb.past}: {unapplied.lower()}.')
        try:
            keys = (
                request.keys
                if request.which == 'selected'
                else to_reduce(self.batch.state(), request.which)
            )
            records = self.batch.reduce(keys)
        except SubmitError as error:
            self._submit_errors = [
                e for e in error.errors if self._placed(e, table.index)
            ]
            unplaced = [e for e in error.errors if e not in self._submit_errors]
            named = row_names(table)
            raise _NotReduced(
                [view.submit_problem(e, named, self._titles).text for e in unplaced],
                len(self._submit_errors),
                verb,
            ) from None
        self._submit_errors = []
        self._list_again()
        n = len(records)
        return f'{verb.ing} {_rows(n)}.' if n else ''

    @_action
    def cancel(self) -> str:
        self.batch.cancel()
        if is_export_spec(self.batch.spec):
            # An upload cannot be stopped once it has started.
            return 'Cancelled the rows not started; a row being exported finishes.'
        return 'Cancelled the rows still running.'

    @_action
    def clear(self, keys: Sequence[str]) -> str:
        """
        Clear the outputs of the rows ``keys``, or of every record of the batch
        if ``keys`` is empty (:meth:`~ess.batch.Batch.clear`).
        """
        self._table(keys)
        if (method := export_method(self.batch.spec)) is not None:
            return f'Nothing was cleared: {not_cleared(method)}.'
        with reject_on_error('Nothing was cleared'):
            self.batch.clear(keys or None)
        cleared = _rows(len(keys)) if keys else 'the batch'
        again = view.verb(self.batch.spec).base
        return f'Cleared the outputs of {cleared}. {again} computes them again.'

    # Follow

    @_action
    def follow(self) -> str:
        """
        Let this batch follow its row source (:meth:`~ess.batch.Intake.follow`).

        Raises :class:`~.errors.Rejected` if it was made without a row source,
        or its source is not registered.
        """
        if self._follows():
            return ''
        with reject_on_error('The batch does not follow'):
            self.pages.intake.follow(self.label)
        return 'Following.'

    @_action
    def stop_following(self) -> str:
        """Stop Follow if this batch follows (:meth:`~ess.batch.Intake.stop`)."""
        if not self._follows():
            return ''
        self.pages.intake.stop(self.label)
        return 'Stopped following.'

    def after_step(self) -> None:
        """
        Show what a step of Follow on this batch changed.

        Lists the files again, since new rows may refer to files that the
        pickers lack. The revision changes only if something the page shows
        changed, so that a polling page receives nothing new otherwise.
        """
        with self.lock:
            try:
                self._list_again()
            finally:
                if any(self._changed()):
                    self._new_revision()

    # Settings

    @_action
    def edit_settings(self, edit: Edit) -> None:
        """Change the settings form. The batch's settings stay until Apply."""
        try:
            self.draft.edit(edit)
        except (KeyError, ValueError) as error:
            raise Rejected(request_error_text(error)) from None

    @_action
    def apply_settings(self) -> str:
        """
        Set the batch's settings to those of the form, unless one is missing or
        the batch refuses one. The form marks a refused setting at its field
        while it holds the value refused.
        """
        given, missing = self.draft.params_and_missing()
        if missing:
            raise Rejected(
                f'Not applied: {view.field_errors_text(missing, self._titles)}.'
            )
        try:
            self.batch.settings = given
        except SubmitError as error:
            self.draft.refuse(given, error.errors)
            raise Rejected(
                f'Not applied: {view.field_errors_text(error.errors, self._titles)}.'
            ) from None
        self._show_settings()
        # An error of a setting belonged to the settings replaced, and Follow
        # tries every row again with these at its next step.
        self._submit_errors = [e for e in self._submit_errors if e.request_key]
        self.pages.last_step.clear_submit_errors(self.label)
        return 'Applied the settings.'

    @_action
    def discard_settings(self) -> None:
        """Show the batch's settings in the form again."""
        self._show_settings()

    def _fill(self, params: Mapping[str, Any]) -> None:
        """
        Show ``params`` in the form, all or none, except those at source
        columns (:meth:`~ess.batch.Batch.settable`). Raises as
        :meth:`Fields.set`.
        """
        self.draft.fill(self.batch.settable(params), self.pages.listing)

    @_action
    def use_settings(self, key: str) -> str:
        """
        Show the settings that the result of row ``key`` was reduced with
        (:meth:`~ess.batch.Batch.settings_of`).
        """
        table = self._table([key])
        name = row_names(table)[key]
        try:
            settings = self.batch.settings_of(key)
        except ValueError as error:
            raise Rejected(f'{request_error_text(error)}.') from None
        self._fill(settings)
        past = view.verb(self.batch.spec).past
        return f'The form shows the settings {name} was {past} with. Apply to use them.'

    # The header

    @_action
    def change(self, edit: HeaderEdit) -> str:
        """
        Set the title and description of the batch
        (:meth:`~ess.batch.BatchManager.change`).

        Raises :class:`~.errors.Rejected`, and changes nothing, if the
        manager raises ``ValueError``.
        """
        try:
            self.pages.intake.manager.change(
                self.label, title=edit.title, description=edit.description
            )
        except ValueError as error:
            raise Rejected(
                f'The batch was not changed: {request_error_text(error)}.'
            ) from None
        return 'Saved.'

    # One row

    @_locked
    def row(self, key: str) -> RowDetail:
        """
        The parameters that the result of row ``key`` was reduced with, and
        those that differ from what the row would use now.
        """
        self._table([key])
        state = self._states([key])[0][key]
        record = state.record
        if record is None or state.spec_changed:
            # another spec's or an unbound spec's params are not this one's
            return RowDetail(key=key, reduced_with=None, created=None, differs=[])
        given = Fields(self.batch.spec.params, self.pages.listing)
        given.set(record.request.params, self.pages.listing)
        return RowDetail(
            key=key,
            reduced_with=forms.tree(given),
            created=record.created,
            differs=[n for n in given.fields if n in (state.changed or ())],
        )

    # The result

    def _views(self) -> Sequence[View]:
        """The views of the batch's spec, or the view "Outputs" if it has none."""
        spec = self.batch.spec
        return self.pages.views.get(spec.name) or [_outputs_view(spec)]

    @_locked
    def plot(
        self,
        keys: Sequence[str],
        title: str | None = None,
        active: str | None = None,
    ) -> Plot:
        """
        The figures of the results among the rows ``keys``, or of the last
        results in table order if none is given, in the view ``title`` of the
        batch's spec, or its first view, and a note of what it shows.

        A view of a kind that overlays, such as
        :class:`~ess.apps.plotting.Curve`, draws every result chosen. Any other
        view draws one result: of the row ``active`` if it is among ``keys``,
        else the first result of the rows ``keys``, or the newest if none is
        given. Raises :class:`~.errors.Rejected` if the spec has no view
        ``title``.
        """
        batch = self.batch
        shown_as = next((v for v in self._views() if title in (None, v.title)), None)
        if shown_as is None:
            raise Rejected(f'There is no view {title}.')
        table = batch.table()
        order = {key: i for i, key in enumerate(table.index)}
        states, _ = self._states(
            sorted({k for k in keys if k in order}, key=order.__getitem__)
            if keys
            else None
        )
        done = [
            s
            for s in states.values()
            if s.record is not None
            and s.record_status is Status.COMPLETED
            and not s.cleared
        ]
        if keys:
            chosen = done
            note = '' if chosen else 'None of the rows selected has a result.'
        else:
            # Follow adds rows at the end, so the last results are the newest.
            chosen = done[-_DRAWN:]
            verb = view.verb(batch.spec).base
            note = f'No results yet. {verb} rows to see them here.' if not done else ''
            if len(done) > _DRAWN:
                note = f'The newest {_DRAWN} of {len(done)}. Select rows to choose.'
        named = distinct_row_names(table)
        if not chosen:
            return Plot(figures=[], note=note)
        if not shown_as.returns.overlay:
            if keys and active in states:
                one = next((s for s in chosen if s.key == active), None)
                if one is None:
                    return Plot(
                        figures=[], note=f'{named[active]} has no result.', row=active
                    )
            else:
                one = chosen[0] if keys else chosen[-1]
            name = named[one.key]
            if keys and len(states) > 1:
                note = (
                    f'Shows {name}, one of {len(states)} rows selected. '
                    'Click a selected row to show it.'
                )
            elif not keys and len(chosen) > 1:
                note = f'Shows {name}, the newest. Click a row to show it.'
            else:
                note = f'Shows {name}.'
            chosen = [one]
        texts: dict[str, str] = {}
        try:
            shown = [
                Shown(
                    s.key,
                    named[s.key],
                    order[s.key],
                    s.status == 'outdated',
                    evaluate(shown_as, batch.client, s.record, batch.spec.outputs),
                )
                for s in chosen
                if s.record is not None
            ]
            if isinstance(value := shown[0].value, Values):
                figures, colors, texts = [], {}, value.texts()
            else:
                figures, colors = plots.drawn(shown)
        except Exception as error:  # a view is code of the application
            return Plot(figures=[], note=f'Cannot draw: {error_text(error)}')
        if isinstance(value, Values) and not texts:
            return Plot(figures=[], note=f'{shown[0].name} has no output to show.')
        row = None if shown_as.returns.overlay else shown[0].key
        kind = shown_as.returns.__name__
        return Plot(
            figures=figures,
            note=note,
            kind=kind,
            colors=colors,
            row=row,
            values=list(texts.items()),
        )

    # Files

    @_locked
    def table_file(self, suffix: str) -> bytes:
        """The batch table with what came of each row, as ``.csv`` or ``.xlsx``."""
        batch = self.batch
        table = frames.with_results(batch, self._states()[0])
        with named_file(f'table{suffix}') as path:
            write_table(table, path)
            return path.read_bytes()

    @_action
    def load_table(self, name: str, content: bytes) -> str:
        """
        Replace the batch table with the rows of a table file.

        Rejected while the form holds a change, since the parameter columns
        may change.
        """
        self._settled()
        try:
            spec = self.batch.spec
            outputs = plain_outputs(spec)
            table = read_file(
                name, content, lambda path: read_table(path, spec.params, outputs)
            )
            with (
                reject_on_write_error()
            ):  # an error of the definitions, not of the file
                self.batch.set_table(table)
        except (ValueError, OSError) as error:
            raise Rejected(f'Cannot load {name}: {request_error_text(error)}') from None
        finally:
            # The rows may refer to files that the listing lacks, even if the
            # table is then rejected.
            self._list_again()
        return f'Loaded {_rows(len(table))} from {name}.'

    @_locked
    def settings_file(self) -> bytes:
        """
        The batch's settings as a YAML template, those at the columns included
        (:func:`~ess.batch.templates.settings_text`).
        """
        if unapplied := self.draft.unapplied():
            raise Rejected(f'{unapplied} first.')
        return settings_text(self.batch, self.batch.client.specs()).encode()

    @_action
    def load_settings(self, name: str, content: bytes) -> str:
        """Show the settings of a YAML template in the form, all or none."""
        cannot = f'Cannot load {name}:'
        with named_file('settings.yaml', content) as path:
            try:
                template = load_template(path)
            except (OSError, ValueError):
                raise Rejected(
                    f'{cannot} it is not a settings file saved from this page.'
                ) from None
        try:
            batch = self.batch
            self._fill(checked_settings(batch.spec, template))
        except (ValueError, KeyError) as error:
            raise Rejected(
                f'{cannot} {forms.message(request_error_text(error))}.'
            ) from None
        return f'The form shows the settings of {name}. Apply to use them.'

    @_locked
    def results_file(self, keys: Sequence[str], format: str | None = None) -> bytes:
        """
        A zip of the results of the done rows among ``keys``, or of all rows,
        each written by the writer named ``format`` of
        :meth:`~.pages.Pages.downloads`, else the first, into a folder named
        by its key, with the rows as ``results.csv``.
        """
        batch = self.batch
        offered = self.pages.downloads(batch.spec)
        chosen = [w for w in offered if format in (None, w.name)]
        if not chosen:
            raise Rejected(f'Not downloaded: this page writes no format {format}.')
        table = batch.table()
        known = [k for k in keys if k in table.index]
        states, _ = self._states(known if keys else None)
        done = [
            k
            for k, s in states.items()
            if s.record_status is Status.COMPLETED and not s.cleared
        ]
        if not done:
            raise Rejected('None of these rows has a result.')
        buffer = io.BytesIO()
        with named_file('results') as folder:
            results = frames.with_results(batch, states, done)
            with reject_on_error('Not downloaded'):
                write = by_writer(batch.client, chosen[0])
                export_table(batch.client, results, folder, write)
            write_table(results, folder / 'results.csv')
            with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(folder.rglob('*')):
                    if path.is_file():
                        archive.write(path, path.relative_to(folder.parent))
        return buffer.getvalue()


class _NotReduced(Rejected):
    """
    A failed submission, with the errors that no cell or setting shows, such
    as a row still running. The state holds the others.
    """

    def __init__(self, errors: list[str], placed: int, verb: view.Verb) -> None:
        if placed:
            errors.append(
                'one value is rejected.'
                if placed == 1
                else f'{placed} values are rejected.'
            )
        super().__init__(f'Nothing was {verb.past}: {"; ".join(errors)}')
