# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A batch application as one object, :class:`App`, which the page and the command
``essbatch`` read.

Guide: ``packages/essbatch/docs/batch.md``, "An application".
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

from pydantic import BaseModel

from ess.apps.plotting import Views
from ess.apps.writers import Writer
from ess.spec import Binding, WorkflowSpec

from .intake import Intake
from .source import RowSource, columns_read, outputs_read, unreadable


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
    ``first``, ``staged``, ``views``, ``writers`` or ``description_templates``
    is not bound in ``bindings``, or a spec in ``views`` has no view or two
    views of one title.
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
    marks: type[BaseModel] | None = None
    """The fields of a run that a person may correct in the Runs view."""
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
    The description template of the results of a spec, by spec name
    (:meth:`~.writing.Writing.description_template`).
    """

    def __post_init__(self) -> None:
        bound = {binding.spec.name for binding in self.bindings}
        named = {
            'first': [b.spec.name for batches in self.first.values() for b in batches],
            'staged': list(self.staged),
            'views': list(self.views),
            'writers': list(self.writers),
            'description_templates': list(self.description_templates),
        }
        for given, specs in named.items():
            if unbound := sorted(set(specs) - bound):
                raise ValueError(f'{given}: no binding of {", ".join(unbound)}')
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
