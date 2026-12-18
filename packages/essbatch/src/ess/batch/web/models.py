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

from ..export import ExportMethod
from ..workflow_map import BatchChoice, Param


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


class ShownColumn(Column):
    """
    A column that the page shows from the rows of a batch read
    (:attr:`~ess.batch.RowSource.shows`): the column ``home_column`` of the
    batch ``home``, titled ``home_title``. An edit of a cell goes to that
    batch, at the row :class:`ShownCell` ``home`` (``POST
    batches/{home}/api/cells``). ``editor`` is that of the column there; a
    cell without ``home`` is not edited.
    """

    home: str
    home_title: str
    home_column: str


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


class ShownCell(Cell):
    """
    A cell of a :class:`ShownColumn`. ``home`` is the key of the row that it
    links to if it links to one row, and that row's column has an editor.
    """

    home: str | None = None


class Row(BaseModel):
    """
    One row of the batch table.

    ``name`` is the row's ``name`` (:func:`~ess.batch.table.row_names`).
    ``distinct_name`` is the name that the tab Result gives the row: ``name``,
    with the key added if another row has that name
    (:func:`~ess.batch.table.distinct_row_names`).
    ``cells`` holds a cell per other note and per parameter column, and
    ``shown`` a cell per column of :class:`State` ``shown``.
    For a row with status ``settings changed``, ``changed`` lists the settings
    changed since its result, such as ``'Binning changed'``. ``newer`` names
    the records that the row reads whose rows have a newer result
    (:func:`~ess.batch.frames.newer_text`), empty if none.
    ``outputs`` holds the text of each output of :class:`State`
    ``output_columns`` that its result returned.
    """

    key: str
    name: str
    distinct_name: str
    status: str
    reason: str
    changed: str = ''
    record: str | None
    result: Literal['current', 'outdated'] | None
    cells: dict[str, Cell]
    shown: dict[str, ShownCell] = {}
    newer: str = ''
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
    """
    The header of the tab "Batch", except ``State.title``. ``settings_fit``
    names the specs whose new batch can start with the settings of this
    batch (:meth:`~ess.batch.Batch.settings_unfit`).
    """

    workflow: str
    spec: str
    description: str
    settings_fit: list[str]


class Network(BaseModel):
    """
    The column of each spec bound in the header of the page, by spec name
    (:meth:`~.pages.Pages.network`).

    A batch that cannot be loaded has no spec (:attr:`BatchRow.spec` is
    ``''``), so it has no column and the page does not draw it. Neither its
    reads nor the reads of it link specs.
    """

    columns: dict[str, int]
    export_column: int | None
    """
    The column of the export specs, after all others; ``None`` if no export
    spec is bound.
    """


class ExportChoice(BaseModel):
    """An export method that the page offers for the batch shown."""

    method: ExportMethod
    title: str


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
    parameter columns except the ``name`` of an export spec,
    ``output_columns`` the plain outputs
    (:func:`~ess.batch.table.plain_outputs`) that are no column of the table,
    and ``shown`` the columns shown from the rows of batches read.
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
    ``proposal`` is that of the workspace, ``None`` for a local workspace.
    """

    revision: int
    start: str
    batches: list[BatchRow]
    network: Network
    label: str
    title: str
    header: HeaderShown
    application: str
    workspace: str
    proposal: str | None
    notes: list[Column]
    columns: list[Column]
    output_columns: list[Column] = []
    shown: list[ShownColumn] = []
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

    ``spec`` and ``workflow`` are the name and the title of its spec, empty
    if the batch cannot be loaded. ``proposal`` is the proposal of the
    workspace if the row source of the batch reads the files table; ``None``
    otherwise, or if the workspace has none.
    ``row_source`` is the name of the row source that it was made from,
    ``None`` if it has none or its ``source.json`` cannot be read.
    ``upstream`` holds the label of each batch that the source reads, by its
    name in :attr:`~ess.batch.RowSource.reads`. ``placed_under`` is the label
    of the batch that this one is placed under, ``None`` if none
    (``web/README.md``, "The browser"). ``export`` is the export method of
    an export batch.
    """

    label: str
    title: str
    description: str
    follows: bool
    spec: str
    workflow: str
    proposal: str | None
    row_source: str | None = None
    upstream: dict[str, str] = {}
    placed_under: str | None = None
    export: ExportMethod | None = None


class Batches(BaseModel):
    """
    The batches of the workspace in the order of the list, with
    ``application``, ``workspace`` and ``proposal`` as in :class:`State`,
    for the page without a batch.
    """

    application: str
    workspace: str
    proposal: str | None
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


class Placeholder(BaseModel):
    """
    A batch that the page offers to make: of the spec ``spec``, titled
    ``workflow``, from the row source ``source``, which reads the batch
    ``after`` as ``read``.

    A spec has a placeholder after the batch ``after`` if a source that can
    fill the spec can read ``after``, and no batch of the spec reads
    ``after``. Of several such sources and reads, it has the first. A spec
    without a batch and without a placeholder after a batch has one
    placeholder with ``after`` and ``read`` ``None``, of the first source
    that can fill it and reads no batch, if there is one. No export spec or
    export batch has a placeholder.

    A batch that cannot be counted (:attr:`BatchCounts.failed`) counts as
    no batch here: no placeholder comes after it, its reads do not remove a
    placeholder, and a spec whose only batch it is has a placeholder with
    ``after`` ``None``.
    """

    spec: str
    workflow: str
    after: str | None
    source: str
    read: str | None


class UnmetNeed(BaseModel):
    """
    Required parameters of a workflow that no batch can give yet
    (:class:`~ess.batch.workflow_map.Unmet`), with titles in place of names:
    those of the parameters, and of the workflows that give them.
    """

    params: list[str]
    givers: list[str]
    batches: list[BatchChoice]


class BatchCounts(BaseModel):
    """
    By batch label: ``rows`` counts the rows by status, ``failed`` is why a
    batch could not be counted, and ``summaries`` holds the summary line of
    each batch whose spec has one (:attr:`~ess.batch.App.summaries`).
    ``placeholders`` are the batches that the page offers to make. ``unmet``
    holds the unmet needs of each spec that has one, by spec name.
    """

    rows: dict[str, dict[str, int]]
    failed: dict[str, str]
    summaries: dict[str, str]
    placeholders: list[Placeholder]
    unmet: dict[str, list[UnmetNeed]]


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

    ``values`` are the label and the text of each value of a view of kind
    ``Values`` (:meth:`~ess.apps.plotting.Values.texts`), such as the files
    that an export wrote.
    """

    figures: list[dict[str, Any]]
    note: str
    kind: str | None = None
    colors: dict[str, str] = {}
    row: str | None = None
    values: list[tuple[str, str]] = []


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
    """
    The rows ``keys`` to draw in the view titled ``view``, or the first view.
    A view of one row draws the row ``active``.
    """

    view: str | None = None
    active: str | None = None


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
