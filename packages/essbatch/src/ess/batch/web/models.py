# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The JSON that the server and the page exchange, as pydantic models, so that
``/docs`` shows them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, model_validator

from ..definition import ExportOptions
from ..export import ExportMethod
from ..workflow_map import BatchChoice, Output, Param


class Alternative(BaseModel):
    value: str
    label: str


class Node(BaseModel):
    """
    One field of a form, with its children.

    ``path`` is the ``loc`` of a :class:`~ess.apps.FieldError` at this field.
    A choice and its ``child``, the field of the chosen alternative, have the
    same path. The ``value`` of a ``pick`` is the label of its option.
    ``inputs`` is a list with an input per element. ``multiselect`` is a list
    of options with a box per option, and its ``value`` holds the labels of
    those ticked. Either is ``unset`` while it has no value, not even the
    empty list. ``column`` is true for a setting whose parameter is a column.
    The setting applies to each row whose cell is empty.
    """

    kind: Literal[
        'input', 'inputs', 'multiselect', 'group', 'choice', 'nothing', 'rows'
    ]
    path: list[str | int]
    label: str
    problem: str | None = None
    hint: str | None = None
    description: str | None = None
    input: Literal['float', 'int', 'text', 'time', 'pick'] | None = None
    value: Any = None
    options: list[str] = []
    elements: list[Node] = []
    children: list[Node] = []
    alternatives: list[Alternative] = []
    chosen: str | None = None
    selector: bool = False
    child: Node | None = None
    columns: Any = None
    unset: bool = False
    column: bool = False


class Edit(BaseModel):
    """
    An edit of a form at ``path``.

    - ``set``: set an input to ``value``, the label of an option for a picker,
      the labels of the options ticked for a multi-select
    - ``choose``: choose the alternative ``value`` of a choice
    - ``add``: add an element to a list
    - ``remove``: remove the element ``value`` of a list, the last if ``None``;
      an unset list becomes the empty list
    - ``reset``: reset a whole parameter to its default, or unset it if it has
      no default
    """

    path: list[str | int]
    op: Literal['set', 'choose', 'add', 'remove', 'reset']
    value: Any = None


class Editor(BaseModel):
    """How the page edits a cell; ``options`` belong to a ``select``."""

    type: Literal['select', 'number', 'text']
    options: list[str] = []


class Column(BaseModel):
    """
    A column of a table.

    ``description`` is that of its parameter or of its field in the notes of
    the row source. ``default`` is the text of the value of an empty cell of
    a parameter column: the batch's setting, else the parameter's default.
    It is shortened as :class:`Cell` ``text`` is; ``default_full_text`` is its
    full label. ``from_source`` is true for a column that the row source
    fills. There an empty cell means that the row is incomplete, and the page
    does not offer "Make this a setting".
    """

    name: str
    title: str
    description: str | None = None
    editor: Editor | None = None
    default: str = ''
    default_full_text: str = ''
    from_source: bool = False


class Cell(BaseModel):
    """
    One cell. ``value`` is where its editor starts, ``text`` is what it shows.
    ``full_text`` is the full label, ``'row 60303 of I(Q): IofQ (11:45)'``
    where ``text`` is ``'60303'``. ``problem`` is why the row cannot be
    reduced, if the reason is at this cell. ``outputs`` are the outputs that
    it refers to, as ``RECORD.OUTPUT``.
    """

    value: Any = None
    text: str = ''
    full_text: str = ''
    problem: str | None = None
    outputs: list[str] = []


class Row(BaseModel):
    """
    One row of the batch table.

    ``name`` is the row's note ``name``, else its key. ``cells`` holds a cell
    per other note and per parameter column.
    For a row with status ``settings changed``, ``changed`` lists the settings
    changed since its result, such as ``'Binning changed'``. ``published`` is
    the catalogue identifier of its published result. ``publishable`` is true
    if its result may be published and is not yet
    (:func:`~ess.batch.state.publishable`). ``newer`` names the records that
    the row reads whose rows have a newer result
    (:func:`~ess.batch.frames.newer_text`), empty if none. ``final`` is
    true if the row is not reduced again (:attr:`~ess.batch.state.RowState.final`).
    ``outputs`` holds the text of each output of :class:`State`
    ``output_columns`` that its result returned.
    """

    key: str
    name: str
    status: str
    reason: str
    changed: str = ''
    record: str | None
    result: Literal['current', 'outdated'] | None
    cells: dict[str, Cell]
    published: str = ''
    publishable: bool = False
    newer: str = ''
    final: bool = False
    outputs: dict[str, str] = {}


class Action(BaseModel):
    """
    The primary button: its ``label``, and ``blocked``, why it is disabled.
    ``verb`` is what its label and its menu do: ``'Export'`` for a batch of
    an export spec.

    ``remaining``, ``again`` and ``settings_changed`` count the rows that a
    :class:`Reduce` of ``'remaining'``, ``'all'`` and ``'settings changed'``
    reduces: a final row is in none. ``progress`` is
    ``[finished, total]`` of the rows submitted since the earliest one still
    running, ``None`` if none is running.
    """

    label: str
    verb: Literal['Reduce', 'Export'] = 'Reduce'
    blocked: str | None
    remaining: int
    again: int
    settings_changed: int = 0
    running: int
    progress: tuple[int, int] | None


class SubmitProblem(BaseModel):
    """
    Why a reduction was rejected, at a cell or a setting.

    The page shows it until that value changes or a reduction succeeds. Apply
    drops those at a setting. ``message`` is the reason alone. ``text`` adds
    the name of the row and the title of the field.
    """

    request_key: str | None
    loc: list[str | int]
    message: str
    text: str


class Following(BaseModel):
    """
    Whether the page's batch follows its row source, with a step every
    ``interval`` seconds.

    ``row_source`` is ``None`` for a batch made without a row source. The
    page then hides "Add rows from the source". While the batch follows,
    ``failure`` is why the last step raised. ``incomplete`` counts the rows of
    the source that the last step left out as incomplete.
    """

    on: bool
    row_source: str | None
    interval: float
    failure: str | None
    incomplete: int = 0


class HeaderShown(BaseModel):
    """The header of the tab "Batch", except ``State.title``."""

    workflow: str
    spec: str
    description: str


class Linked(BaseModel):
    """One batch of a :class:`Chain`. A removed batch has only its ``label``."""

    label: str
    workflow: str = ''
    """The title of its spec; empty if the batch cannot be loaded."""
    proposal: str | None = None
    """
    The proposal of the workspace if the row source of the batch reads the
    files table; ``None`` otherwise, or if the workspace has none.
    """
    export: ExportMethod | None = None
    """The export method of an export batch; ``None`` for any other batch."""
    chip: str = ''
    """
    What the chain shows of an export batch after its batch read:
    ``'SciCat export'`` or ``'Files export'``, or its title where another
    export batch of that batch read has the same method.
    """
    exported: tuple[int, int] | None = None
    """The rows of an export batch with status ``done``, and all its rows."""


class Chain(BaseModel):
    """
    The batch shown, the batches that it reads and the batches that read it,
    by level. Levels: ``web/README.md``, "The browser".

    With ``Runs``; ``I(Q)``, which reads ``Runs``; and ``Subtracted``, which
    reads both::

        # chain of Subtracted: upstream [[Runs], [I(Q)]], downstream []
        # chain of Runs:       upstream [], downstream [[I(Q)], [Subtracted]]
    """

    upstream: list[list[Linked]]
    shown: Linked
    downstream: list[list[Linked]]
    exports: list[Linked] = []
    """
    The export batches of the batch shown. An export batch is in no level:
    the chain of an export batch ends with it, after its batch read.
    """


class ExportChoice(BaseModel):
    """An export method that the page offers for the batch shown."""

    method: ExportMethod
    title: str


class Format(BaseModel):
    """
    A format offered in the tab "Export". ``outputs`` are the outputs that its
    writer reads, ``None`` if it writes the outputs chosen in the export options.
    """

    name: str
    title: str
    description: str
    outputs: list[str] | None


class ExportShown(BaseModel):
    """
    The tab "Export". ``catalogue`` is true if the page can publish.
    ``description_template`` is filled per row and precedes the description of
    the ``options`` (:meth:`~ess.batch.writing.Writing.description_template`).

    ``problem`` is why the ``options`` write nothing: their format is not
    among ``formats``, or the batch cannot fill the description template
    (:meth:`~ess.batch.writing.Writing.unfilled`). ``unpublishable`` is what
    the options lack to publish
    (:attr:`~ess.batch.definition.ExportOptions.lacking`).
    """

    options: ExportOptions
    description_template: str
    formats: list[Format]
    outputs: list[Output]
    catalogue: bool
    problem: str
    unpublishable: str


class Download(BaseModel):
    """A format in which the page downloads results: its writer's ``name``."""

    name: str
    title: str
    description: str


class State(BaseModel):
    """
    What the page of a batch shows, except a row's details and the plot.

    ``start`` changes when the server restarts, ``revision`` with each change.
    ``notes`` are the note columns except ``name``, ``columns`` the
    parameter columns except ``name``, and ``output_columns`` the outputs of
    text, a number, or true or false (:func:`~ess.batch.export.plain_outputs`)
    that are no column of the table.
    ``settings_unapplied`` is true while the form holds a change that is not
    applied. ``settings_problem`` lists the settings that the form cannot
    show, what the form misses, and why the batch rejects its settings.
    ``may_be_columns`` are the parameters without a column whose cell the
    page can edit. ``downloads`` are the formats of the menu Files, the
    default first, none for an export batch (:meth:`~.pages.Pages.downloads`).
    ``export_methods`` are those of "+ Export", none for a
    batch whose spec cannot be exported and for an export batch. ``views``
    are the titles of the views of the results, the first the default.
    ``notice`` is what the request that returns this state did.
    """

    revision: int
    start: str
    batches: list[BatchRow]
    chain: Chain
    label: str
    title: str
    header: HeaderShown
    application: str
    folder: str
    notes: list[Column]
    columns: list[Column]
    output_columns: list[Column] = []
    rows: list[Row]
    counts: dict[str, int]
    action: Action
    settings: list[Node]
    settings_problem: str | None
    settings_unapplied: bool
    may_be_columns: list[str]
    submit_errors: list[SubmitProblem]
    follow: Following
    files_problem: str | None
    export: ExportShown
    export_methods: list[ExportChoice] = []
    downloads: list[Download] = []
    views: list[str]
    notice: str = ''


class RowDetail(BaseModel):
    """
    The parameters that a row's result was reduced with, and ``differs``, the
    names of those that differ from what the row would be reduced with now.
    ``reduced_with`` is ``None`` if the row has no record, or one of another
    spec or an unbound spec.
    """

    key: str
    reduced_with: list[Node] | None
    created: datetime | None
    differs: list[str]


class BatchRow(BaseModel):
    """
    A batch of the workspace, and whether it follows its row source.

    ``row_source`` is the name of the row source that it was made from,
    ``None`` if it has none or its ``source.json`` cannot be read.
    ``upstream`` holds the label of each batch that the source reads, by its
    name in :attr:`~ess.batch.RowSource.reads`. ``export`` is the export
    method of an export batch.
    """

    label: str
    title: str
    description: str
    follows: bool
    row_source: str | None = None
    upstream: dict[str, str] = {}
    export: ExportMethod | None = None


class Batches(BaseModel):
    """
    The batches of the workspace, with ``application`` as in :class:`State`,
    for the page without a batch.
    """

    application: str
    rows: list[BatchRow]


class SpecChoice(BaseModel):
    """
    A spec offered for a new batch. ``params`` are those that may be columns:
    the ones that the row source fills first. ``default_columns`` are the
    columns of a new batch without a row source unless a person unticks
    them: each required parameter that holds a reference or a file.
    """

    name: str
    title: str
    params: list[Param]
    default_columns: list[str] = []


class SourceChoice(BaseModel):
    """
    A row source offered for a new batch, ``name=None`` for none.
    ``source_columns`` are the parameters that it fills. ``specs`` are the
    specs that fit it.

    ``reads`` states, for a person, what the source reads of each batch, by
    its name in :attr:`~ess.batch.RowSource.reads`, such as
    ``a batch of I(Q) with the column run``. ``upstream`` holds the batches
    that it can read under each name.
    """

    name: str | None
    source_columns: list[str]
    specs: list[SpecChoice]
    reads: dict[str, str] = {}
    upstream: dict[str, list[BatchChoice]] = {}


class SourceRow(BaseModel):
    """
    A row of a row source, as a dialog lists it. ``cells`` holds the text of
    each note. ``mark`` is ``incomplete`` if a cell that the source fills is
    empty. For the range of a new batch, it is ``taken`` or ``left out``.
    """

    key: str
    name: str
    cells: dict[str, str]
    mark: Literal['incomplete', 'taken', 'left out', '']


class SourceRows(BaseModel):
    columns: list[Column]
    rows: list[SourceRow]


class BatchCounts(BaseModel):
    """
    By batch label: ``rows`` counts the rows by status, and ``failed`` is why
    a batch could not be counted.
    """

    rows: dict[str, dict[str, int]]
    failed: dict[str, str]


class Plot(BaseModel):
    """
    Plotly figures of results, none if there is nothing to draw: one, or one
    per image of ``Images``, titled by ``layout.meta.label``. ``note``
    describes what they show, and ``kind`` names the kind of the view drawn
    (:mod:`ess.apps.plotting`), such as ``Image``.

    ``colors`` maps each name in the legend to its colour. That is the key of
    its row, for a view that draws a curve per row. A view that draws one row
    sets ``row`` to the key of that row, and names each curve, or each marker
    of an image, by its label.

    For a spec without a view, ``outputs`` are the title and the text of each
    output of one row (:func:`~ess.batch.export.plain_outputs` with lists),
    such as the files that an export wrote.
    """

    figures: list[dict[str, Any]]
    note: str
    kind: str | None = None
    colors: dict[str, str] = {}
    row: str | None = None
    outputs: list[tuple[str, str]] = []


# Requests


class Key(BaseModel):
    key: str


class Keys(BaseModel):
    keys: list[str] = []


class ResultsDownload(Keys):
    """
    The results of the rows ``keys``, or of all, written by the writer named
    ``format``, else the default one.
    """

    format: str | None = None


class PlotView(Keys):
    """The rows ``keys`` to draw in the view titled ``view``, or the first view."""

    view: str | None = None


class CellEdit(BaseModel):
    """
    Sets the cells of ``column`` of the rows ``keys`` to ``value``, which is
    the label of the option for a ``select``.
    """

    keys: list[str]
    column: str
    value: Any = None


class Reduce(BaseModel):
    """
    Which rows to reduce (:func:`~ess.batch.state.to_reduce`), or ``keys``
    for ``'selected'``.
    """

    which: Literal['remaining', 'settings changed', 'all', 'selected'] = 'remaining'
    keys: list[str] = []


class NewBatch(BaseModel):
    """
    A request for a new batch of ``spec``.

    With a ``source``, ``first``, ``last`` and ``later`` choose its rows
    among the complete rows of the source (:class:`~ess.batch.Range`).
    ``upstream`` holds the label of each batch that the source reads, by its
    name in :attr:`~ess.batch.RowSource.reads`.
    The columns that the source fills are columns whether or not
    ``parameter_columns`` lists them.
    The batch starts with the settings of the batch ``settings_from``, else
    with the application's settings for ``spec``. With ``follow``, the new
    batch follows its source.
    """

    title: str
    description: str = ''
    source: str | None = None
    first: str | None = None
    last: str | None = None
    spec: str
    parameter_columns: list[str] = []
    settings_from: str | None = None
    later: bool = False
    follow: bool = False
    upstream: dict[str, str] = {}

    @model_validator(mode='after')
    def _follows_a_source(self) -> Self:
        if self.follow and self.source is None:
            raise ValueError('a batch follows its source, and none is given')
        return self


class Value(BaseModel):
    """A value of a column, as ``text``, and the ``key`` of a row with it."""

    key: str
    text: str


class MakeColumn(BaseModel):
    """Makes the parameter ``name`` a column with empty cells."""

    name: str


class MakeSetting(BaseModel):
    """
    Makes the column ``name`` a setting with the value of row ``key``, or
    with the value that every row has if ``key`` is ``None``.
    """

    name: str
    key: str | None = None


class HeaderEdit(BaseModel):
    title: str
    description: str = ''


class NewExport(BaseModel):
    """A request for an export batch of the batch shown, by ``method``."""

    method: ExportMethod


class Made(BaseModel):
    """The label of the new batch."""

    label: str


class RemoveBatch(BaseModel):
    """Removes the batch; with ``clear``, the outputs of its records first."""

    clear: bool = False


class Notice(BaseModel):
    """What an action of the workspace did, in words for a person."""

    notice: str


class Home(BaseModel):
    """The URL of the page that the header links to; ``None`` if none."""

    url: str | None


class WorkspaceRow(BaseModel):
    """
    A workspace of the root folder. ``problem`` states why it cannot be
    opened; ``open`` is true while it is open in this server. If its
    ``workspace.json`` cannot be read, its title is ``name``, and its proposal
    and file source are ``None``.
    """

    name: str
    title: str
    description: str
    proposal: str | None
    files: str | None
    open: bool
    problem: str | None


class WorkspaceList(BaseModel):
    """
    The workspaces of the root folder, and the file sources that a new
    workspace may have.
    """

    application: str
    allowed: list[str]
    rows: list[WorkspaceRow]


class NewWorkspace(BaseModel):
    """A request for a new workspace: its folder ``name`` and its header."""

    name: str
    title: str
    description: str = ''
    proposal: str
    files: str
