# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
What a client lists now, looked up once for a refresh of all views.

Stands in for queries the client lacks: records by output type, and short record
labels (scipp/essapps#95).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Union

from pydantic.fields import FieldInfo
from pydantic_core import to_json

from ess.spec import File, FileRef, OutputRef, field_types
from ess.spec.field_types import FileKind, List
from ess.spec.refs import Ref, as_ref, iter_refs

from .client import Client
from .files import Selector, offered
from .records import Record, SpecId, Status


class Listing:
    """
    The records of ``client``, and the files and outputs that a request may
    refer to now, each with a label, looked up once for a refresh of all views.

    Given the ``previous`` listing, it reads only the records that changed
    since, and copies the rest from ``previous``, which stays unchanged.
    ``cursor`` is the position in :meth:`~ess.apps.Client.changes` that the
    listing is up to date with. ``records`` are oldest first. ``status`` holds
    the status of each record, and ``readable`` the names of its outputs that
    may be read. ``specs`` holds the spec of each record of a bound spec, by
    record ID. A record of an unbound spec is labelled by its spec's name and
    version, its outputs by their names, and none of its outputs is offered.

    Labels are computed from all listed records, so a label that depends on
    other records needs no read::

        Find centre (11:45)                 a record: its spec's title, local time
        BeamCentre (11:45)                  an output: its type's name
        Find centre (11:45, 2f9c01)         a record whose label would repeat
        BeamCentre (11:45, centre)          an output whose label would repeat
        BeamCentre (11:45, centre, 2f9c01)  ... and would still repeat

    ``origin`` names where a record comes from, ``None`` if it cannot. A label
    of a record that it names starts with that name::

        row 2 of Cans: Find centre (11:45)
        row 2 of Cans: BeamCentre (11:45)

    A column whose header states what its cells are shows shorter texts
    (:meth:`column_texts`).
    """

    def __init__(
        self,
        client: Client,
        previous: Listing | None = None,
        *,
        origin: Callable[[Record], str | None] = lambda _: None,
    ) -> None:
        self._client = client
        self._metadata: dict[FileRef, dict[str, Any]] = {}
        self._unknown: set[FileRef] = set()
        self._listed: dict[str, list[FileRef]] = {}
        self._files: dict[File, dict[str, FileRef]] = {}
        changes = client.changes(after=0 if previous is None else previous.cursor)
        self.cursor = changes.cursor
        changed = client.records(ids=changes.records)
        old = [] if previous is None else previous.records
        known = {r.id for r in old}
        self.records = old + [r for r in changed if r.id not in known]
        specs = {SpecId.of(spec): spec for spec in client.specs()}
        self.specs = {} if previous is None else dict(previous.specs)
        self.status = {} if previous is None else dict(previous.status)
        self.readable = {} if previous is None else dict(previous.readable)
        statuses = client.status(changed)
        readable = client.readable(changed)
        bound = client.bound(changed)
        self.specs |= {
            r.id: specs[r.spec] for r, b in zip(changed, bound, strict=True) if b
        }
        self.status |= {r.id: s for r, s in zip(changed, statuses, strict=True)}
        self.readable |= {r.id: n for r, n in zip(changed, readable, strict=True)}
        self._origins = {r.id: origin(r) for r in self.records}
        named = {
            r.id: '' if (o := self._origins[r.id]) is None else f'{o}: '
            for r in self.records
        }
        self._by_id = {r.id: r for r in self.records}
        self._newest: dict[tuple[str | None, str], Record] = {}
        for r in self.records:
            row = (r.label, r.member)
            if r.member is not None and (
                row not in self._newest or r.created >= self._newest[row].created
            ):
                self._newest[row] = r
        self.labels = _labels(
            {r.id: (named[r.id] + self.title(r), r, (r.id[:6],)) for r in self.records}
        )
        self._output_labels = _labels(
            {
                r.ref(name): (
                    named[r.id] + self.type_name(r, name),
                    r,
                    (name, r.id[:6]),
                )
                for r in self.records
                for name in r.outputs
            }
        )
        self._outputs = [
            (
                self.output_label(record.ref(name)),
                record.ref(name),
                self.specs[record.id].outputs.model_fields[name].annotation,
            )
            for record in reversed(self.records)
            if record.id in self.specs
            for name in self.readable[record.id]
        ]

    @property
    def pending(self) -> list[Record]:
        """The records listed as pending."""
        return [r for r in self.records if self.status[r.id] is Status.PENDING]

    def title(self, record: Record) -> str:
        """
        The title of a record's spec, or its name and version, ``centre/v1``, if
        the record is of an unbound spec.
        """
        spec = self.specs.get(record.id)
        return str(record.spec) if spec is None else spec.title

    def type_name(self, record: Record, name: str) -> str:
        """
        The name of the type of an output, without ``| None``, or the output's
        name if its record is of an unbound spec.
        """
        if (spec := self.specs.get(record.id)) is None:
            return name
        info = spec.outputs.model_fields[name]
        return field_types.type_name(field_types.value_type(info.annotation))

    def is_group(self, record: Record, name: str) -> bool:
        """
        Whether an output of a record of a bound spec is a group.

        Raises ``KeyError`` for a record of an unbound spec, since only its
        stored value shows whether it is a ``DataGroup``.
        """
        info = self.specs[record.id].outputs.model_fields[name]
        return field_types.is_group(field_types.value_type(info.annotation))

    def reads(self, record: Record) -> list[str]:
        """The label of each file and output that the record's request refers to."""
        return [
            self.file_label(ref) if isinstance(ref, FileRef) else self.output_label(ref)
            for _, ref in iter_refs(record.request.params)
        ]

    def files(self, marker: File) -> dict[str, FileRef]:
        """
        The files to offer for a file field with ``marker``, by label, in the
        order measured.

        These are the files that :func:`~ess.apps.files.offered` accepts.
        """
        if marker not in self._files:
            self._files[marker] = {}
            for ref in self._list(Selector.of(marker)):
                fields = self._known(ref)
                if offered(marker, fields):
                    role = f' ({fields["role"]})' if 'role' in fields else ''
                    self._files[marker][_file_label(ref, fields) + role] = ref
        return self._files[marker]

    def listed(self, selector: Selector) -> dict[FileRef, dict[str, Any]]:
        """The files of ``selector``, with their metadata, looked up once."""
        return {ref: self._metadata[ref] for ref in self._list(selector)}

    def _list(self, selector: Selector) -> list[FileRef]:
        """The files of ``selector``, with their metadata read in one call."""
        if (key := repr(selector)) not in self._listed:
            listed = self._client.files.list(selector)
            unknown = [ref for ref in listed if ref not in self._metadata]
            found = self._client.files.metadata(unknown)
            self._metadata |= dict(zip(unknown, found, strict=True))
            self._listed[key] = listed
        return self._listed[key]

    def _known(self, ref: FileRef) -> dict[str, Any]:
        """The metadata of a file, looked up once; ``KeyError`` if unknown."""
        if ref in self._unknown:
            raise KeyError(ref)
        if ref not in self._metadata:
            try:
                self._metadata[ref] = self._client.files.metadata(ref)
            except KeyError:
                self._unknown.add(ref)
                raise
        return self._metadata[ref]

    def file_label(self, ref: FileRef) -> str:
        """
        The label of a file, as in :meth:`files` without its role.

        The label is the reference itself if it is a name, such as
        ``file(run=1)``, or if the file source no longer has the file.
        """
        try:
            return _file_label(ref, self._known(ref))
        except KeyError:
            return str(ref)

    def output_label(self, ref: OutputRef) -> str:
        """The label of an output, or the reference if its record is not listed."""
        return self._output_labels.get(ref, str(ref))

    def text(self, value: Any) -> str:
        """
        The text that a table shows for a value.

        A file or an output is shown by its label, a list as its items' texts
        joined by commas, a dict as JSON, and ``None`` as ``none``.
        """
        return self._text(value, self._label)

    def _label(self, ref: Ref) -> str:
        if isinstance(ref, FileRef):
            return self.file_label(ref)
        return self.output_label(ref)

    def _text(self, value: Any, shown: Callable[[Ref], str]) -> str:
        """:meth:`text`, with each file and output shown by ``shown``."""
        if (ref := as_ref(value)) is not None:
            return shown(ref)
        if isinstance(value, list):
            return ', '.join(self._text(item, shown) for item in value)
        if isinstance(value, dict):
            return to_json(value).decode()
        return 'none' if value is None else str(value)

    def column_texts(self, values: Sequence[Any], info: FieldInfo) -> list[str]:
        """
        The short text of each cell of one column.

        ``info`` is the field of the column. A file shows its run number in a
        column of runs, else its label. An output of a row's record shows the
        row's ``member``. It adds what tells it from the other cells, and its
        label replaces it if two references would still show alike::

            run 60301                          60301
            row 60303 of I(Q): IofQ (11:45)    60303
              if the column refers to rows of more than one batch   row 60303 of I(Q)
              if the field also accepts a value, such as a number   row 60303 of I(Q)
              if another output of the spec fits too                60303: Sample
              if the row has a newer record                         60303 (11:45)

        Any other value shows its :meth:`text`.
        """
        field = field_types.shape(info.annotation, field_types.field_metadata(info))
        if isinstance(field.inline, List):
            field = field_types.shape(field.inline.element)
        runs = (
            isinstance(field.inline, FileKind)
            and field.inline.marker.metadata['kind'] == 'raw'
        )
        tp = Union[field.referenced] if field.referenced else None  # noqa: UP007
        refs = {ref for v in values for _, ref in iter_refs({'': v})}
        rows = [
            self._by_id.get(ref.record) for ref in refs if isinstance(ref, OutputRef)
        ]
        labels = {r.label for r in rows if r is not None and r.member is not None}
        # A bare key could be read as a value of the field, such as the number 2.
        valued = field.inline is not None and not isinstance(field.inline, FileKind)
        one_batch = len(labels) == 1 and not valued
        short = {
            ref: (self._run_text(ref) if runs else self.file_label(ref))
            if isinstance(ref, FileRef)
            else self._short_output(ref, tp, one_batch=one_batch)
            for ref in refs
        }
        twice = {t for t, n in Counter(short.values()).items() if n > 1}

        return [
            self._text(v, lambda r: self._label(r) if short[r] in twice else short[r])
            for v in values
        ]

    def _run_text(self, ref: FileRef) -> str:
        """
        The run number of a file, ``60301`` for ``run 60301``, or its label if
        it has no run.
        """
        try:
            metadata = self._known(ref)
        except KeyError:
            return str(ref)
        run = metadata.get('run')
        return str(ref) if run is None else str(run)

    def _short_output(self, ref: OutputRef, tp: Any, *, one_batch: bool) -> str:
        """
        The key of the row of an output's record, with what the full label
        holds that the column does not (see :meth:`column_texts`).
        """
        record = self._by_id.get(ref.record)
        if record is None or record.member is None or ref.key is not None:
            return self.output_label(ref)
        spec = self.specs.get(record.id)
        origin = self._origins[record.id]
        if spec is None or (not one_batch and origin is None):
            return self.output_label(ref)
        text = record.member if one_batch else origin
        outputs = spec.outputs.model_fields
        fitting = [
            n
            for n, i in outputs.items()
            if tp is None or field_types.fits(i.annotation, tp)
        ]
        if fitting != [ref.output]:
            text += f': {field_types.title(ref.output, outputs[ref.output])}'
        if self._newest[record.label, record.member].id != record.id:
            text += f' ({record.created.astimezone():%H:%M})'
        return text

    def fitting(self, tp: Any) -> dict[str, OutputRef]:
        """The outputs a request may reference that fit ``tp``, newest first."""
        return {
            label: ref for label, ref, out in self._outputs if field_types.fits(out, tp)
        }


def _labels[K](named: Mapping[K, tuple[str, Record, tuple[str, ...]]]) -> dict[K, str]:
    """
    ``name (time)`` of each key, with as many of its tags as it takes to tell
    it from each other key.
    """
    labels = {
        k: f'{name} ({record.created.astimezone():%H:%M}'
        for k, (name, record, _) in named.items()
    }
    for i in range(max((len(tags) for *_, tags in named.values()), default=0)):
        counts = Counter(labels.values())
        for k, label in labels.items():
            if counts[label] > 1:
                labels[k] = f'{label}, {named[k][2][i]}'
    return {k: f'{label})' for k, label in labels.items()}


def _file_label(ref: FileRef, metadata: Mapping[str, Any]) -> str:
    """
    ``run 101`` where the metadata has a run, else the file's identity.

    The contract of a file source defines no metadata field except ``proposal``.
    """
    run = metadata.get('run')
    return str(ref) if run is None else f'run {run}'
