# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A batch application as one object, :class:`App`, which the page and the command
``essbatch`` read.

Guide: ``packages/essbatch/docs/batch.md``, "An application".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.apps.plotting import Views
from ess.apps.protocol import RecordBinding
from ess.apps.writers import SCIPP_HDF5, Writer
from ess.spec import Binding, WorkflowSpec

from .export import (
    EXPORT_METHODS,
    EXPORT_SPEC_PREFIXES,
    CatalogueExport,
    ExportMethod,
    FilesExport,
    export_source,
    export_source_name,
    export_spec,
    exported_output,
)
from .intake import Intake
from .source import RowSource, columns_read, outputs_read, unreadable

if TYPE_CHECKING:
    import pandas as pd

    from ess.apps.scicat import Catalogue


@dataclass(frozen=True, kw_only=True)
class FirstBatch:
    """A batch that a workspace opened with no batch gets."""

    source: str
    """The name of the row source of the batch."""
    spec: WorkflowSpec[Any, Any]
    title: str
    follow: bool = False
    parameter_columns: Sequence[str] = ()
    """Parameters of ``spec`` that become columns, besides the source columns."""
    reads: Mapping[str, str] = field(default_factory=dict)
    """
    The title of the first batch that the row source reads, made before this
    one in the same list, by its name in :attr:`~.source.RowSource.reads`.
    """


@dataclass(frozen=True, kw_only=True)
class Bound:
    """
    An application bound for one workspace (:meth:`App.bind`): the bindings
    that the workspace runs, and where its export batches export to.
    """

    bindings: list[Binding[Any, Any] | RecordBinding]
    exports: Path
    """
    The exports root (batch.md, "Exports").
    """
    catalogue: Callable[[str], Catalogue] | None
    """Returns the catalogue of a proposal; ``None``: no export to the catalogue."""


FILE_SOURCE_KINDS = ('local', 'scicat')
"""The kinds of file source: the part of ``WorkspaceHeader.files`` before ``:``."""


@dataclass(frozen=True, kw_only=True)
class App:
    """
    What a batch application gives the page and ``essbatch``.

    Raises ``ValueError`` if a source reads outputs of a batch that no spec
    bound gives, a key of ``first`` is no kind of file source, a first batch
    has no row source in ``sources``, the ``reads`` of a first batch do not
    name, for each batch that its source reads, one first batch made before
    it that the source can read (:func:`~.source.unreadable`), a spec named in
    ``first``, ``staged``, ``views``, ``writers``, ``description_templates``
    or ``summaries`` is not bound in ``bindings``, a spec in ``views`` has no
    view or two views of one title, a writer reads an output that its spec
    lacks or two writers of a spec have one format, a description template
    holds a placeholder that is not a name or is a column of an export batch,
    or a source has the name of an export source.

    The batch layer derives an export spec per export method for each spec
    bound that can be exported, and its export row source
    (:attr:`export_specs`, :attr:`export_sources`). :meth:`bind` binds them
    with the bindings.
    """

    title: str
    bindings: Sequence[Binding[Any, Any]]
    """The reductions that a workspace runs."""
    sources: Mapping[str, RowSource] = field(default_factory=dict)
    """The row sources, by name."""
    staged: Collection[str] = frozenset()
    """The spec names whose batches reduce through a stage."""
    first: Mapping[str, Sequence[FirstBatch]] = field(default_factory=dict)
    """
    The batches that a workspace opened with no batch gets, in the order they
    are made, by the kind of its file source (:data:`FILE_SOURCE_KINDS`).
    """
    views: Views = field(default_factory=dict)
    """
    The views of the results of a spec that the page offers, by spec name
    (:data:`~ess.apps.plotting.Views`). The first is the one the page shows
    until a person chooses another.
    """
    writers: Mapping[str, Sequence[Writer]] = field(default_factory=dict)
    """
    The file formats of the results of a spec, besides scipp HDF5, by spec name.
    """
    description_templates: Mapping[str, str] = field(default_factory=dict)
    """
    The description template of the results of a spec, by spec name: the
    ``about`` of each row of an export batch (:func:`~.export.export_source`).
    """
    summaries: Mapping[str, Callable[[pd.DataFrame], str]] = field(default_factory=dict)
    """
    By spec name: returns the one-line summary of a batch from its batch
    table, such as ``'runs 60301\N{EN DASH}60327'``. The header of the page
    shows it.

    Each open page asks for the counts of the batches about every 2 s, and
    each time the function runs for every batch of its spec, so keep it
    cheap. An exception fails that request (``GET api/batches/counts``).
    """

    def __post_init__(self) -> None:
        bound = {binding.spec.name for binding in self.bindings}
        named = {
            'first': [b.spec.name for batches in self.first.values() for b in batches],
            'staged': list(self.staged),
            'views': list(self.views),
            'writers': list(self.writers),
            'description_templates': list(self.description_templates),
            'summaries': list(self.summaries),
        }
        for given, specs in named.items():
            if unbound := sorted(set(specs) - bound):
                raise ValueError(f'{given}: no binding of {", ".join(unbound)}')
        specs = {binding.spec.name: binding.spec for binding in self.bindings}
        for name, given in self.writers.items():
            outputs = specs[name].outputs.model_fields
            for writer in given:
                if unknown := sorted(set(writer.outputs or ()) - outputs.keys()):
                    raise ValueError(
                        f'writers: {writer.name} reads {", ".join(unknown)}, '
                        f'which {name} does not output'
                    )
            formats = [w.name for w in (*given, SCIPP_HDF5)]
            if twice := sorted({f for f in formats if formats.count(f) > 1}):
                raise ValueError(
                    f'writers: two writers of {name} have the format {", ".join(twice)}'
                )
        for name, views in self.views.items():
            titles = [view.title for view in views]
            if not titles:
                raise ValueError(f'views: {name} has no view')
            if twice := sorted({t for t in titles if titles.count(t) > 1}):
                raise ValueError(
                    f'views: {name} has two views titled {", ".join(twice)}'
                )
        for name, source in self.sources.items():
            for read, model in source.batches_read.items():
                reads_outputs = set(model.model_fields) - set(columns_read(model))
                if reads_outputs and not any(
                    _gives_outputs(binding.spec, model) for binding in self.bindings
                ):
                    raise ValueError(
                        f'sources: {name} reads outputs of a batch as {read}, and '
                        'no spec bound has exactly one output that fits each '
                        f'field of {model.__name__} typed Referenced[T]'
                    )
        for kind, batches in self.first.items():
            if kind not in FILE_SOURCE_KINDS:
                raise ValueError(
                    f'first: {kind!r} is no kind of file source, such as '
                    f'{" or ".join(map(repr, FILE_SOURCE_KINDS))}'
                )
            for position, batch in enumerate(batches):
                try:
                    self._check_first(batch, batches[:position])
                except ValueError as error:  # noqa: PERF203
                    raise ValueError(f'first[{kind!r}]: {error}') from None
        try:
            exported = self.export_sources
        except ValueError as error:
            raise ValueError(f'description_templates: {error}') from None
        for binding in self.bindings:
            if binding.spec.name.startswith(EXPORT_SPEC_PREFIXES):
                raise ValueError(
                    f'bindings: {binding.spec.name} starts like the name of an '
                    'export spec, which the batch layer makes; name the spec '
                    'otherwise'
                )
        if taken := sorted(set(self.sources) & set(exported)):
            raise ValueError(
                f'sources: {", ".join(taken)} is the name of an export source, '
                'which the batch layer makes: name the source otherwise'
            )

    @cached_property
    def _exported(self) -> dict[str, WorkflowSpec[Any, Any]]:
        """The specs bound that can be exported, the highest version of a name."""
        found: dict[str, WorkflowSpec[Any, Any]] = {}
        for binding in self.bindings:
            spec = binding.spec
            if (other := found.get(spec.name)) is None or other.version < spec.version:
                found[spec.name] = spec
        return {n: s for n, s in found.items() if exported_output(s) is not None}

    def formats(self, spec: str) -> list[Writer]:
        """The writers of the results of the spec named ``spec``, the default first."""
        return [*self.writers.get(spec, ()), SCIPP_HDF5]

    @cached_property
    def export_specs(self) -> dict[str, dict[ExportMethod, WorkflowSpec[Any, Any]]]:
        """
        The export spec of each export method, by the name of the spec that it
        exports (:func:`~.export.export_spec`).
        """
        return {
            name: {
                method: export_spec(
                    spec,
                    method,
                    formats=[w.name for w in self.formats(name)],
                )
                for method in EXPORT_METHODS
            }
            for name, spec in self._exported.items()
        }

    @cached_property
    def export_sources(self) -> dict[str, RowSource]:
        """The export row source of each spec that can be exported, by its name."""
        return {
            export_source_name(name): export_source(
                spec, self.description_templates.get(name, '')
            )
            for name, spec in self._exported.items()
        }

    @property
    def row_sources(self) -> dict[str, RowSource]:
        """:attr:`sources` and :attr:`export_sources`, which an intake registers."""
        return {**self.sources, **self.export_sources}

    def bind(
        self,
        *,
        exports: Path,
        catalogue: Callable[[str], Catalogue] | None = None,
    ) -> Bound:
        """
        :attr:`bindings` and a binding of each export spec, with where they
        export to.

        Without ``catalogue``, the catalogue export specs are bound all the
        same, and each record of them fails and says that the server has no
        catalogue.
        """
        made: list[Binding[Any, Any] | RecordBinding] = list(self.bindings)
        for name, specs in self.export_specs.items():
            formats = self.formats(name)
            made.append(FilesExport(specs['files'], formats, exports))
            made.append(CatalogueExport(specs['catalogue'], formats, catalogue))
        return Bound(bindings=made, exports=exports, catalogue=catalogue)

    def _check_first(self, batch: FirstBatch, before: Sequence[FirstBatch]) -> None:
        """
        Raise ``ValueError`` unless ``batch`` has a row source, and its
        ``reads`` name, for each batch that the source reads, one of
        ``before`` that the source can read.
        """
        if (source := self.sources.get(batch.source)) is None:
            raise ValueError(f'no row source {batch.source!r}')
        models = source.batches_read
        for name in batch.reads:
            if name not in models:
                raise ValueError(
                    f'{batch.title!r} reads a batch as {name}, and its source '
                    f'{batch.source} reads no batch of that name'
                )
        for name, model in models.items():
            if name not in batch.reads:
                raise ValueError(
                    f'{batch.title!r}: its source {batch.source} reads a batch as '
                    f'{name}: give the title of that batch in reads'
                )
            title = batch.reads[name]
            read = [b for b in before if b.title == title]
            if len(read) != 1:
                found = 'several first batches' if read else 'no first batch'
                raise ValueError(
                    f'{batch.title!r} reads {title!r} as {name}, and {found} made '
                    f'before it {"have" if read else "has"} that title'
                )
            (first,) = read
            made = self.sources[first.source]
            columns = {*made.fills.model_fields, *made.notes.model_fields}
            if why := unreadable(
                model, first.spec, columns | set(first.parameter_columns)
            ):
                raise ValueError(
                    f'{batch.title!r} cannot read {title!r} as {name}: {"; ".join(why)}'
                )


def _gives_outputs(spec: WorkflowSpec[Any, Any], model: type[BaseModel]) -> bool:
    """Whether ``spec`` has one output for each field of ``model`` that reads one."""
    try:
        outputs_read(model, spec)
    except ValueError:
        return False
    return True


def create_first(intake: Intake, batches: Sequence[FirstBatch]) -> None:
    """
    Make ``batches`` with the rows that are complete now, in order, each
    reading the batches that its :attr:`FirstBatch.reads` state.
    """
    made: dict[str, str] = {}
    for first in batches:
        batch = intake.create(
            first.spec.name,
            title=first.title,
            source=first.source,
            follow=first.follow,
            parameter_columns=first.parameter_columns,
            upstream={name: made[title] for name, title in first.reads.items()},
        )
        made[first.title] = batch.label


def imported(name: str) -> Any:
    """
    The object that ``package.module:NAME`` refers to.

    Raises ``ValueError`` if the module cannot be imported or has no ``NAME``.
    """
    module, colon, attribute = name.partition(':')
    if not (module and colon and attribute):
        raise ValueError(f'{name}: name it as package.module:NAME')
    try:
        found = import_module(module)
    except Exception as error:  # any error of the module's code, too
        raise ValueError(
            f'{name}: cannot import {module}: {type(error).__name__}: {error}'
        ) from None
    if not hasattr(found, attribute):
        raise ValueError(f'{name}: the module {module} has no {attribute}')
    return getattr(found, attribute)


def imported_app(name: str) -> App:
    """The :class:`App` that ``package.module:NAME`` refers to; else ``ValueError``."""
    app = imported(name)
    if not isinstance(app, App):
        raise ValueError(
            f'{name} is a {type(app).__name__}, not an application (ess.batch.App)'
        )
    return app
