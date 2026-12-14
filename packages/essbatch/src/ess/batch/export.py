# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Exports: the results of a batch taken away, as files or to the catalogue.

An export is a batch (ADR 0017): an export spec per export method of each spec
that can be exported (:func:`export_spec`), an export row source that reads the
results of a batch (:func:`export_source`), and a binding per method that
receives its record (:class:`FilesExport`, :class:`CatalogueExport`).
:func:`create_export` makes an export batch.

:func:`export_table` writes a folder per row by a :data:`RowWriter`, such as
one writer (:func:`by_writer`): what the page downloads and ``essbatch export``
writes, outside any export batch.
"""

from __future__ import annotations

import logging
import re
import shutil
import string
import tempfile
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args, get_origin

import pandas as pd
import scipp as sc
from pydantic import AfterValidator, BaseModel, Field, create_model

from ess.apps import writers
from ess.apps.client import Client
from ess.apps.fields import OneOf
from ess.apps.records import Record, Status
from ess.apps.writers import SCIPP_HDF5, DatasetMetadata, Person, Writer
from ess.spec import Referenced, WorkflowSpec, field_types, outputs_fitting

from .source import FromBatch, RowSource
from .table import cell_text

if TYPE_CHECKING:
    from ess.apps.scicat import Catalogue

    from .intake import Intake
    from .manager import BatchManager
    from .reduction import Batch

type RowWriter = Callable[[str, Record, Path], None]
"""Writes the result of a row, given its key and record, into a new folder."""


def by_writer(client: Client, writer: Writer = SCIPP_HDF5) -> RowWriter:
    """
    A :data:`RowWriter` that writes with ``writer``, naming the dataset by the
    key of the row.

    A writer of chosen outputs writes each output that the record returned.
    """
    return lambda key, record, directory: writers.write(
        client,
        record,
        writer,
        DatasetMetadata(name=key),
        directory,
        client.readable([record])[0],
    )


def export_table(
    client: Client, table: pd.DataFrame, directory: Path, write: RowWriter
) -> None:
    """
    Writes the result of each row whose record completed, and whose outputs
    are not cleared, to ``directory / key``, with ``write``.

    ``table`` is indexed by key. The record of a row is the one in the column
    ``record``, so a later reduction under the same label does not change what
    is exported. Each folder is replaced whole. A row is written to a
    temporary folder in ``directory`` first, so a row whose writing fails
    leaves the folder of its key as it was.

    Raises ``ValueError`` before anything is written if ``table`` cannot be
    exported, such as a table without a column ``record``.
    """
    if 'record' not in table:
        raise ValueError('the table has no column record: reduce it first')
    keys = [str(k) for k in table.index]
    if bad := sorted(k for k in keys if k in ('', '.', '..') or Path(k).name != k):
        raise ValueError(f'not the name of a folder: {", ".join(map(repr, bad))}')
    if len(set(keys)) < len(keys):
        raise ValueError('two rows of the table have one key')
    ids = dict(zip(keys, table['record'].astype(str), strict=True))
    try:
        records = client.records(ids=sorted(i for i in ids.values() if i))
    except KeyError as error:
        raise ValueError(f'the workspace has no record {error.args[0]}') from None
    status = dict(zip((r.id for r in records), client.status(records), strict=True))
    cleared = dict(zip((r.id for r in records), client.cleared(records), strict=True))
    by_id = {
        r.id: r
        for r in records
        if status[r.id] is Status.COMPLETED and not cleared[r.id]
    }
    directory.mkdir(parents=True, exist_ok=True)
    for key, i in ids.items():
        if i in by_id:
            record = by_id[i]
            _replace(directory / key, lambda new, k=key, r=record: write(k, r, new))


def _replace(folder: Path, write: Callable[[Path], None]) -> None:
    """
    Replace ``folder`` whole by what ``write`` writes into a new folder. It
    writes into a temporary folder next to it first, so a write that fails
    leaves ``folder`` as it was.
    """
    with tempfile.TemporaryDirectory(dir=folder.parent) as temporary:
        written = Path(temporary) / folder.name
        write(written)
        if folder.exists():
            shutil.rmtree(folder)
        written.rename(folder)


# Export specs: an export is a batch of one


type ExportMethod = Literal['files', 'catalogue']
"""Where an export spec exports a result: a folder of the server, or the catalogue."""

EXPORT_METHODS: tuple[ExportMethod, ...] = ('files', 'catalogue')

PLACEHOLDERS = ('title', 'name', 'key')
"""
The placeholders of a description template (:func:`export_source`):
the title of the batch read, and the name (:func:`~.table.row_names`) and the
key of the row.
"""


def placeholders(text: str) -> list[str]:
    """
    The placeholders of ``text``, in order: ``['title', 'key']`` for
    ``'{title} of {key}'``.

    Raises ``ValueError`` for braces that do not match, and for a placeholder
    that is not a name, such as ``{title:>9}``, ``{title!r}`` or ``{0}``.
    """
    try:
        parsed = [
            (name, spec, conversion)
            for _, name, spec, conversion in string.Formatter().parse(text)
            if name is not None
        ]
    except ValueError as error:
        raise ValueError(f'braces that do not match: {error}') from None
    for name, spec, conversion in parsed:
        if not name.isidentifier() or spec or conversion:
            written = name + (f'!{conversion}' if conversion else '')
            written += f':{spec}' if spec else ''
            raise ValueError(
                f'a placeholder is a name in braces, such as {{key}}, not {{{written}}}'
            )
    return [name for name, _, _ in parsed]


ROW_PLACEHOLDERS = ('name', 'key')
"""The placeholders of the dataset name of an export: the row's name and key."""


class FilesExported(BaseModel):
    """The outputs of a files export: the folder, and the names of its files."""

    folder: str = Field(title='Folder')
    files: list[str] = Field(title='Files')


class CatalogueExported(BaseModel):
    """The output of a catalogue export: the identity of the dataset."""

    pid: str = Field(title='Dataset')


def _dataset_name(name: str) -> str:
    """``name`` if its placeholders are those of :data:`ROW_PLACEHOLDERS`."""
    if bad := [p for p in placeholders(name) if p not in ROW_PLACEHOLDERS]:
        raise ValueError(f'a name may hold {{name}} and {{key}}, not {{{bad[0]}}}')
    if not name.strip():
        raise ValueError('a name is not empty')
    return name


DatasetName = Annotated[str, AfterValidator(_dataset_name)]
"""The name of a dataset, with the placeholders :data:`ROW_PLACEHOLDERS`."""

_OUTPUTS: dict[ExportMethod, type[BaseModel]] = {
    'files': FilesExported,
    'catalogue': CatalogueExported,
}


def export_method(spec: WorkflowSpec[Any, Any]) -> ExportMethod | None:
    """The export method of ``spec`` if it is an export spec, else ``None``."""
    for method, outputs in _OUTPUTS.items():
        if spec.outputs is outputs:
            return method
    return None


def is_export_spec(spec: WorkflowSpec[Any, Any]) -> bool:
    """
    Whether ``spec`` is an export spec, which an application does not write.

    The records of an export spec are never cleared: their outputs are what
    was exported (:func:`not_cleared`).
    """
    return export_method(spec) is not None


def runs_once(spec: WorkflowSpec[Any, Any]) -> bool:
    """
    Whether a row of a batch of ``spec`` is reduced once: a catalogue export
    spec, since a dataset is not replaced.
    """
    return export_method(spec) == 'catalogue'


def not_cleared(method: ExportMethod, label: str) -> str:
    """
    Why the outputs of the export batch ``label`` are not cleared::

        its outputs are the files it exported, in exports/x; removing the batch
        deletes them
    """
    if method == 'files':
        return (
            f'its outputs are the files it exported, in exports/{label}; '
            'removing the batch deletes them'
        )
    return 'its outputs are the datasets it exported, which stay in SciCat'


def exported_output(spec: WorkflowSpec[Any, Any]) -> str | None:
    """
    The output of ``spec`` that an export batch refers to: the first output of
    a group type that no other output of ``spec`` has. ``None`` if no output
    is so, and ``spec`` cannot be exported.
    """
    for name, info in spec.outputs.model_fields.items():
        tp, _ = field_types.optional(info.annotation)
        if not field_types.is_group(tp):
            continue
        fitting = [f for f in outputs_fitting(spec, tp) if not f.element]
        if len(fitting) == 1:
            return name
    return None


def export_spec_name(spec: str, method: ExportMethod) -> str:
    """The name of the export spec of the spec named ``spec`` by ``method``."""
    return f'export-{method}-{spec}'


def export_source_name(spec: str) -> str:
    """The name of the export row source of the spec named ``spec``."""
    return f'export-{spec}'


def export_spec(
    spec: WorkflowSpec[Any, Any],
    method: ExportMethod,
    *,
    formats: Sequence[str],
) -> WorkflowSpec[Any, Any]:
    """
    The export spec of ``spec`` by ``method``.

    Its params are those of ``batch.md``, "Exports". ``formats`` are the
    names of the writers that ``format`` accepts, the default first.

    Raises ``ValueError`` if ``spec`` cannot be exported (:func:`exported_output`).
    """
    output = exported_output(spec)
    if output is None:
        raise ValueError(
            f'{spec.name} has no output of a group type of its own, so it cannot '
            'be exported'
        )
    tp, _ = field_types.optional(spec.outputs.model_fields[output].annotation)
    outputs = tuple(spec.outputs.model_fields)
    required = method == 'catalogue'
    contact: Any = (Annotated[str, Field(min_length=1)], ...) if required else (str, '')
    fields: dict[str, Any] = {
        'result': (Referenced[tp], Field(title='Result')),
        'name': (str, Field(default='', title='Name')),
        'about': (str, Field(default='', title='About')),
        'dataset_name': (DatasetName, Field(default='{name}', title='Dataset name')),
        'description': (str, ''),
        'format': (Annotated[str, OneOf(tuple(formats))], formats[0]),
        'outputs': (list[Annotated[str, OneOf(outputs)]], list(outputs)),
        'keywords': (list[str], []),
        'owner': contact,
        'contact_email': contact,
    }
    params = create_model(f'{_class_name(spec.name)}{method.title()}Export', **fields)
    where = 'to files' if method == 'files' else 'to the catalogue'
    return WorkflowSpec(
        name=export_spec_name(spec.name, method),
        version=1,
        title=f'{spec.title} {where}',
        description=f'Exports the results of {spec.title} {where}.',
        params=params,
        outputs=_OUTPUTS[method],
    )


def _class_name(name: str) -> str:
    """A class name made of a spec name: ``LokiIofq`` for ``loki-iofq``."""
    return ''.join(p.title() for p in re.split(r'[^0-9A-Za-z]+', name) if p)


def export_source(spec: WorkflowSpec[Any, Any], template: str = '') -> RowSource:
    """
    The export row source of ``spec``: a row per row of a batch of ``spec``,
    keyed alike, which refers to the result of the row if its status is
    ``done`` or ``settings changed``.

    It fills ``result``; ``name``, the note ``name`` of the row read, empty
    if it has none; and ``about``: ``template`` filled per row with
    ``{title}``, the title of the batch read, ``{name}``, the name of the row
    read or else its key, ``{key}``, and the columns of the batch read, each
    cell as text. Without ``template``, ``about`` is empty. A batch that lacks
    a column of ``template`` cannot be read (:func:`~.source.unreadable`).
    ``{title}`` is empty where the frame of the batch read has no title, as
    outside :class:`~.intake.Intake`.

    Raises ``ValueError`` if ``spec`` cannot be exported
    (:func:`exported_output`), or if ``template`` has a placeholder that is
    not a name (:func:`.definition.placeholders`) or is a column of the
    export batch.
    """
    output = exported_output(spec)
    if output is None:
        raise ValueError(f'{spec.name} cannot be exported')
    tp, _ = field_types.optional(spec.outputs.model_fields[output].annotation)
    columns = [p for p in placeholders(template) if p not in PLACEHOLDERS]
    if own := [c for c in columns if c in _FILLED]:
        raise ValueError(
            f'the description template of {spec.name} holds {{{own[0]}}}, which '
            'is a column of an export batch, not of the batch read'
        )
    read = create_model(
        'ResultsRead',
        result=(Referenced[tp], ...),
        name=(str | None, None),
        **dict.fromkeys(columns, (str | None, ...)),
    )
    fills: dict[str, Any] = {
        'result': (Referenced[tp], ...),
        'name': (str, ...),
        'about': (str, ...),
    }

    def rows(results: pd.DataFrame) -> pd.DataFrame:
        names = ['' if pd.isna(name) else str(name) for name in results['name']]
        title = results.attrs.get('title', '')
        about = [
            template.format_map(
                {c: cell_text(results.at[key, c]) for c in columns}
                | {'title': title, 'name': name or key, 'key': key}
            )
            for key, name in zip(results.index, names, strict=True)
        ]
        return pd.DataFrame(
            {'result': results['result'], 'name': names, 'about': about},
            index=results.index,
        )

    return RowSource(
        rows,
        fills=create_model('ExportFills', **fills),
        reads={'results': FromBatch(read, statuses=('done', 'settings changed'))},
        description=(
            f'A row per row of a batch of {spec.title} that has a result, done '
            'or with changed settings, keyed alike.'
        ),
    )


_FILLED = ('result', 'name', 'about')
"""The parameters of an export spec that its row source fills."""


def exports_root(folder: Path) -> Path:
    """The exports root of a workspace in ``folder`` unless a deployment gives one."""
    return folder / 'exports'


def _check_folder_name(name: str | None, what: str) -> str:
    if name is None or name in ('', '.', '..') or Path(name).name != name:
        raise ValueError(
            f'an export to files is written to <exports>/<label>/<key>, and its '
            f'{what} {name!r} is not the name of a folder'
        )
    return name


def _write_result(
    record: Record, client: Client, offered: Sequence[Writer], folder: Path
) -> tuple[Record, DatasetMetadata, Writer]:
    """
    Write the result that the export ``record`` refers to into the new
    ``folder``, by the params of ``record``; the result, its metadata and the
    writer.
    """
    params = record.request.params
    ref = params['result']
    (result,) = client.records(ids=[ref.record])
    key = record.member or result.member or result.id
    texts = (params['about'], params['description'])
    metadata = DatasetMetadata(
        name=params['dataset_name'].format_map(
            {'name': params['name'] or key, 'key': key}
        ),
        owner=params['owner'],
        contact_email=params['contact_email'],
        description='\n\n'.join(t for t in texts if t),
        keywords=tuple(params['keywords']),
    )
    chosen = [w for w in offered if w.name == params['format']]
    if not chosen:
        raise ValueError(
            f'the format {params["format"]} has no writer in this application: '
            f'choose one of {", ".join(w.name for w in offered)}'
        )
    (writer,) = chosen
    writers.write(client, result, writer, metadata, folder, params['outputs'])
    return result, metadata, writer


@dataclass(frozen=True)
class FilesExport:
    """
    The binding of a files export spec: writes the result of a record into
    ``<root>/<label>/<key>``, replacing that folder whole.

    ``writers`` are those that the spec offers as ``format``.
    """

    spec: WorkflowSpec[Any, Any]
    writers: Sequence[Writer]
    root: Path

    def compute_record(self, record: Record, client: Client) -> FilesExported:
        label = _check_folder_name(record.label, 'label')
        key = _check_folder_name(record.member, 'key')
        folder = self.root / label / key
        folder.parent.mkdir(parents=True, exist_ok=True)
        _replace(folder, lambda new: _write_result(record, client, self.writers, new))
        files = sorted(p.name for p in folder.iterdir())
        return FilesExported(folder=str(folder), files=files)


@dataclass(frozen=True)
class CatalogueExport:
    """
    The binding of a catalogue export spec: publishes the result of a record
    as a new derived dataset (:func:`ess.apps.scicat.publish`).

    It refuses a result that a completed record of an export spec of its name
    exported already, or that an earlier record exported in this process. A
    record cancelled during its upload leaves a dataset that no record
    states: a warning in the log names it.

    Parameters
    ----------
    writers:
        Those that the spec offers as ``format``.
    catalogue:
        Returns the catalogue of a proposal, called once per proposal at the
        first export. Without it, each record fails and says so.
    """

    spec: WorkflowSpec[Any, Any]
    writers: Sequence[Writer]
    catalogue: Callable[[str], Catalogue] | None = None
    _catalogues: dict[str, Catalogue] = field(
        default_factory=dict, compare=False, repr=False
    )
    # The dataset of each result exported in this process, by record ID: a
    # record completes only after compute_record returns, so the records alone
    # do not show an export that another worker has just made.
    _exported: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    _lock: threading.Lock = field(
        default_factory=threading.Lock, compare=False, repr=False
    )

    def compute_record(self, record: Record, client: Client) -> CatalogueExported:
        if self.catalogue is None:
            raise RuntimeError(
                'no catalogue to export to: open the workspace with a catalogue, '
                'or export to files'
            )
        from ess.apps.scicat import publish  # needs the extra scicat

        ref = record.request.params['result']
        with self._lock:
            pid = self._exported.get(ref.record) or _published(
                record, client, ref.record
            )
            if pid is not None:
                raise ValueError(
                    f'the result {ref.record} is in the catalogue already, as '
                    f'{pid}; a result is exported to the catalogue once'
                )
            if record.proposal not in self._catalogues:
                self._catalogues[record.proposal] = self.catalogue(record.proposal)
            catalogue = self._catalogues[record.proposal]
            with tempfile.TemporaryDirectory() as temporary:
                folder = Path(temporary) / 'files'
                result, metadata, writer = _write_result(
                    record, client, self.writers, folder
                )
                files = sorted(folder.iterdir())
                try:
                    pid = publish(
                        catalogue, client, result, files, metadata, writer.name
                    )
                except FileExistsError:
                    raise RuntimeError(
                        f'files of the result {result.id} are on the file server '
                        'already, from an upload whose record did not complete: '
                        f'look for the record {result.id} in the catalogue'
                    ) from None
            self._exported[ref.record] = pid
        log = logging.getLogger(__name__)
        if client.status([record])[0] is not Status.PENDING:
            log.warning(
                'record %s was cancelled during its upload: the dataset %s of '
                'the result %s has no record',
                record.id,
                pid,
                result.id,
            )
        else:
            log.info(
                'exported %s of record %s to the catalogue as %s',
                ref.output,
                result.id,
                pid,
            )
        return CatalogueExported(pid=pid)


def _published(record: Record, client: Client, result: str) -> str | None:
    """
    The identity of the dataset that a completed record of an export spec of
    the name of the spec of ``record``, of any version, published of the
    record ``result``, else ``None``.
    """
    exports = [
        r
        for r in client.records()
        if r.id != record.id
        and r.spec.name == record.spec.name
        and _record_of(r.request.params.get('result')) == result
    ]
    for other, status in zip(exports, client.status(exports), strict=True):
        if status is Status.COMPLETED:
            if 'pid' not in client.readable([other])[0]:
                return 'a dataset'
            return output_text(client.output(other, 'pid'))
    return None


def _record_of(reference: Any) -> str | None:
    """The record that ``reference``, a param of a request, refers to."""
    if isinstance(reference, Mapping):  # a request of a spec no longer bound
        return reference.get('record')
    return getattr(reference, 'record', None)


def output_text(value: Any) -> str:
    """
    An output ``value`` as text: a list as one item per line. An output of a
    record of a spec no longer bound is shown as a ``DataGroup`` of its value.
    """
    if isinstance(value, sc.DataGroup) and 'value' in value:
        value = value['value']
    if isinstance(value, list | tuple):
        return '\n'.join(str(v) for v in value)
    return str(value)


_PLAIN = (str, int, float, bool)


def plain_outputs(
    spec: WorkflowSpec[Any, Any], *, lists: bool = False
) -> tuple[str, ...]:
    """
    The plain outputs of ``spec``: its outputs of text, a number, or true or
    false, such as the ``pid`` of a catalogue export, which a column can show.
    With ``lists``, also those of a list of such, such as the ``files`` of a
    files export.
    """
    names = []
    for name, info in spec.outputs.model_fields.items():
        tp, _ = field_types.optional(info.annotation)
        if tp in _PLAIN or (
            lists and get_origin(tp) is list and get_args(tp)[0] in _PLAIN
        ):
            names.append(name)
    return tuple(names)


def output_texts(
    client: Client, record: Record, names: Sequence[str]
) -> dict[str, str]:
    """
    The outputs ``names`` that the completed ``record`` returned, by name,
    each as :func:`output_text`.
    """
    readable = client.readable([record])[0]
    return {n: output_text(client.output(record, n)) for n in names if n in readable}


def export_settings(
    manager: BatchManager, label: str, contact: Person | None = None
) -> dict[str, Any]:
    """
    The first settings of an export batch of the batch ``label``: the title of
    the batch before ``{name}`` as the dataset name, its description, and
    ``contact`` as owner and contact, such as the principal investigator.
    """
    header = manager.headers()[label]
    title = header.title.replace('{', '{{').replace('}', '}}')
    settings = {'dataset_name': f'{title} {{name}}', 'description': header.description}
    if contact is not None:
        settings |= {'owner': contact.name, 'contact_email': contact.email}
    return settings


_TITLES: dict[ExportMethod, str] = {
    'files': 'Files export',
    'catalogue': 'SciCat export',
}
"""The end of the title of an export batch, by its method."""


def export_title(title: str, method: ExportMethod, taken: Collection[str] = ()) -> str:
    """
    The title of an export batch by ``method`` of a batch titled ``title``,
    with the first number that no title of ``taken`` has with it::

        export_title('I(Q)', 'files', ['I(Q): Files export'])
        # 'I(Q): Files export 2'
    """
    first = f'{title}: {_TITLES[method]}'
    n, free = 1, first
    while free in taken:
        n += 1
        free = f'{first} {n}'
    return free


_WHERE: dict[ExportMethod, str] = {'files': 'files', 'catalogue': 'SciCat'}


def export_refusal(intake: Intake, label: str, method: ExportMethod) -> str | None:
    """
    Why the batch ``label`` may get no export batch by ``method``, or ``None``
    if it may (:func:`create_export`).

    Raises as :meth:`.manager.BatchManager.batch` raises.
    """
    manager = intake.manager
    headers = manager.headers()
    title = headers[label].title
    spec = manager.batch(label).spec
    if is_export_spec(spec):
        return f'{title} is an export batch; export the batch it reads'
    if export_spec_name(spec.name, method) not in {s.name for s in manager.specs()}:
        return (
            f'{title}: the application exports no result of {spec.name} '
            f'to {_WHERE[method]}'
        )
    if method == 'catalogue':
        for other, its in manager.exports().items():
            if its == method and label in intake.upstream(other).values():
                return (
                    f'{title} has an export batch to SciCat already: '
                    f'{headers[other].title}'
                )
    return None


def export_methods(
    intake: Intake, label: str, *, catalogue: bool
) -> list[ExportMethod]:
    """
    The methods by which the batch ``label`` may get an export batch
    (:func:`create_export`); the catalogue only with ``catalogue``.

    Raises as :meth:`.manager.BatchManager.batch` raises.
    """
    return [
        method
        for method in EXPORT_METHODS
        if (catalogue or method != 'catalogue')
        and export_refusal(intake, label, method) is None
    ]


def create_export(
    intake: Intake,
    label: str,
    method: ExportMethod,
    *,
    contact: Person | None = None,
    title: str | None = None,
    settings: Mapping[str, Any] | None = None,
    follow: bool = False,
    export_label: str | None = None,
) -> Batch:
    """
    Make an export batch of the batch ``label`` by ``method``, with every row
    that has a result now and the first settings of :func:`export_settings`,
    ``settings`` on top; its ``Batch``. The title is that of
    :func:`export_title` unless given.

    Raises ``KeyError`` if no batch has ``label``, and ``ValueError`` with
    the reason of :func:`export_refusal`, or as :meth:`.intake.Intake.create`
    raises.
    """
    if (refused := export_refusal(intake, label, method)) is not None:
        raise ValueError(refused)
    manager = intake.manager
    headers = manager.headers()
    header = headers[label]
    spec = manager.batch(label).spec.name
    return intake.create(
        export_spec_name(spec, method),
        title=(
            export_title(header.title, method, [h.title for h in headers.values()])
            if title is None
            else title
        ),
        source=export_source_name(spec),
        upstream={'results': label},
        settings={**export_settings(manager, label, contact), **(settings or {})},
        follow=follow,
        label=export_label,
    )
