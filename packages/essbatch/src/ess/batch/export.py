# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Exports: the results of a batch taken away, as files or to the catalogue.

An export is a batch (ADR 0017): an export spec per export method of each spec
that can be exported (:func:`export_spec`), an export row source that reads the
results of a batch (:func:`export_source`), and a binding per method that
receives its record (:class:`FilesExport`, :class:`CatalogueExport`).
:func:`create_export` makes an export batch.

:func:`export_table` writes a folder per row by a :data:`RowWriter`, by the
export options of the batch (:meth:`.writing.Writing.by_options`), or with one
writer (:func:`by_writer`), such as scipp HDF5 for a table of no batch.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import pandas as pd
from pydantic import AfterValidator, BaseModel, Field, create_model

from ess.apps import writers
from ess.apps.client import Client
from ess.apps.fields import OneOf
from ess.apps.records import Record, Status
from ess.apps.writers import SCIPP_HDF5, DatasetMetadata, Person, Writer
from ess.spec import Referenced, WorkflowSpec, field_types, outputs_fitting

from .definition import PLACEHOLDERS, placeholders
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

ROW_PLACEHOLDERS = ('row', 'key')
"""The placeholders of the dataset name of an export: the row and its key."""


class FilesExported(BaseModel):
    """The outputs of a files export: the folder, and the names of its files."""

    folder: str
    files: list[str]


class CatalogueExported(BaseModel):
    """The output of a catalogue export: the identity of the dataset."""

    pid: str


def _dataset_name(name: str) -> str:
    """``name`` if its placeholders are those of :data:`ROW_PLACEHOLDERS`."""
    if bad := [p for p in placeholders(name) if p not in ROW_PLACEHOLDERS]:
        raise ValueError(f'a name may hold {{row}} and {{key}}, not {{{bad[0]}}}')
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
    """Whether ``spec`` is an export spec, which an application does not write."""
    return export_method(spec) is not None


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
    about: bool = False,
) -> WorkflowSpec[Any, Any]:
    """
    The export spec of ``spec`` by ``method``.

    Its params are those of ``batch.md``, "Exports". ``formats`` are the
    names of the writers that ``format`` accepts, the default first. With
    ``about``, the params have the parameter ``about``: the description
    template of ``spec`` filled per row.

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
        'row': (str, Field(title='Row')),
    }
    if about:
        fields['about'] = (str, Field(title='About'))
    fields |= {
        'dataset_name': (DatasetName, Field(default='{row}', title='Dataset name')),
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

    It fills ``result``, ``row``, the note ``name`` of the row read or else
    its key, and, with ``template``, ``about``: ``template`` filled per row
    with ``{title}``, the title of the batch read, ``{name}``, ``{key}``, and
    the columns of the batch read, each cell as text.

    Raises ``ValueError`` if ``spec`` cannot be exported
    (:func:`exported_output`), or ``template`` has a placeholder that is not
    a name (:func:`.definition.placeholders`).
    """
    output = exported_output(spec)
    if output is None:
        raise ValueError(f'{spec.name} cannot be exported')
    tp, _ = field_types.optional(spec.outputs.model_fields[output].annotation)
    columns = [p for p in placeholders(template) if p not in PLACEHOLDERS]
    if 'result' in columns:
        raise ValueError(
            f'the description template of {spec.name} holds {{result}}, which '
            'an export reads as the result'
        )
    read = create_model(
        'ResultsRead',
        result=(Referenced[tp], ...),
        name=(str | None, None),
        **dict.fromkeys(columns, (str | None, None)),
    )
    fills: dict[str, Any] = {'result': (Referenced[tp], ...), 'row': (str, ...)}
    if template:
        fills['about'] = (str, ...)

    def rows(results: pd.DataFrame) -> pd.DataFrame:
        names = [
            key if pd.isna(name) or not str(name) else str(name)
            for key, name in results['name'].items()
        ]
        made = pd.DataFrame(
            {'result': results['result'], 'row': names}, index=results.index
        )
        if template:
            title = results.attrs.get('title', '')
            made['about'] = [
                template.format_map(
                    {c: cell_text(results.at[key, c]) for c in columns}
                    | {'title': title, 'name': name, 'key': key}
                )
                for key, name in zip(results.index, names, strict=True)
            ]
        return made

    return RowSource(
        rows,
        fills=create_model('ExportFills', **fills),
        reads={'results': FromBatch(read, statuses=('done', 'settings changed'))},
        description=(
            f'A row per row of a batch of {spec.title} that has a result, done '
            'or with changed settings, keyed alike.'
        ),
    )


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
    texts = (params.get('about', ''), params['description'])
    metadata = DatasetMetadata(
        name=params['dataset_name'].format_map({'row': params['row'], 'key': key}),
        owner=params['owner'],
        contact_email=params['contact_email'],
        description='\n\n'.join(t for t in texts if t),
        keywords=tuple(params['keywords']),
    )
    (writer,) = [w for w in offered if w.name == params['format']]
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

    def compute_record(self, record: Record, client: Client) -> CatalogueExported:
        if self.catalogue is None:
            raise RuntimeError(
                'this server has no catalogue to export to: start it with a '
                'catalogue, or export to files'
            )
        from ess.apps.scicat import publish  # needs the extra scicat

        ref = record.request.params['result']
        if (pid := _published(record, client, ref.record)) is not None:
            raise ValueError(
                f'the result {ref.record} is in the catalogue already, as {pid}; '
                'a result is exported to the catalogue once'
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
            pid = publish(catalogue, client, result, files, metadata, writer.name)
        # A process that stops before the record completes leaves a dataset
        # that no record states; the log names it.
        logging.getLogger(__name__).info(
            'exported %s of record %s to the catalogue as %s',
            ref.output,
            result.id,
            pid,
        )
        return CatalogueExported(pid=pid)


def _published(record: Record, client: Client, result: str) -> str | None:
    """
    The identity of the dataset that a completed record of the spec of
    ``record`` published of the record ``result``, else ``None``.
    """
    exports = [
        r
        for r in client.records()
        if r.id != record.id
        and r.spec == record.spec
        and getattr(r.request.params.get('result'), 'record', None) == result
    ]
    for other, status in zip(exports, client.status(exports), strict=True):
        if status is Status.COMPLETED:
            readable = 'pid' in client.readable([other])[0]
            return client.output(other, 'pid') if readable else 'a dataset'
    return None


def export_settings(
    manager: BatchManager, label: str, contact: Person | None = None
) -> dict[str, Any]:
    """
    The first settings of an export batch of the batch ``label``: the title of
    the batch before ``{row}`` as the dataset name, its description, and
    ``contact`` as owner and contact, such as the principal investigator.
    """
    header = manager.headers()[label]
    title = header.title.replace('{', '{{').replace('}', '}}')
    settings = {'dataset_name': f'{title} {{row}}', 'description': header.description}
    if contact is not None:
        settings |= {'owner': contact.name, 'contact_email': contact.email}
    return settings


def create_export(
    intake: Intake,
    label: str,
    method: ExportMethod,
    *,
    contact: Person | None = None,
    title: str | None = None,
    follow: bool = False,
    export_label: str | None = None,
) -> Batch:
    """
    Make an export batch of the batch ``label`` by ``method``, with every row
    that has a result now and the first settings of :func:`export_settings`;
    its ``Batch``. The title is ``'<title of the batch>: <method>'`` unless
    given.

    Raises ``KeyError`` if no batch has ``label``, and ``ValueError`` if its
    spec cannot be exported, ``intake`` lacks its export source, or as
    :meth:`.intake.Intake.create` raises.
    """
    manager = intake.manager
    header = manager.headers()[label]
    spec = manager.batch(label).spec.name
    return intake.create(
        export_spec_name(spec, method),
        title=f'{header.title}: {method}' if title is None else title,
        source=export_source_name(spec),
        upstream={'results': label},
        settings=export_settings(manager, label, contact),
        follow=follow,
        label=export_label,
    )
