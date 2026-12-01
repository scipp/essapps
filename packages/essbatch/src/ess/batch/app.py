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
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ess.apps.writers import Writer
from ess.spec import Binding, WorkflowSpec

from .intake import Intake
from .source import RowSource

if TYPE_CHECKING:
    from .plots import Draw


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


FILE_SOURCE_KINDS = ('local', 'scicat')
"""The kinds of file source: the part of ``WorkspaceHeader.files`` before ``:``."""


@dataclass(frozen=True, kw_only=True)
class App:
    """
    What a batch application gives the page and ``essbatch``.

    Raises ``ValueError`` if a key of ``first`` is no kind of file source, a
    first batch has no row source in ``sources`` or reads the batches of a spec
    of which no first batch is made before it, or a spec named in ``first``,
    ``staged``, ``draw`` or ``writers`` is not bound in ``bindings``.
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
    are made, by the kind of its file source (:data:`FILE_SOURCE_KINDS`). A
    first batch whose row source reads a batch reads the one made before it of
    that spec.
    """
    marks: type[BaseModel] | None = None
    """The fields of a run that a person may correct in the Runs view."""
    draw: Mapping[str, Draw] = field(default_factory=dict)
    """How the page draws the results of a spec, by spec name."""
    writers: Mapping[str, Sequence[Writer]] = field(default_factory=dict)
    """
    The file formats of the results of a spec, besides scipp HDF5, by spec name.
    """

    def __post_init__(self) -> None:
        bound = {binding.spec.name for binding in self.bindings}
        named = {
            'first': [b.spec.name for batches in self.first.values() for b in batches],
            'staged': list(self.staged),
            'draw': list(self.draw),
            'writers': list(self.writers),
        }
        for given, specs in named.items():
            if unbound := sorted(set(specs) - bound):
                raise ValueError(f'{given}: no binding of {", ".join(unbound)}')
        for kind, batches in self.first.items():
            if kind not in FILE_SOURCE_KINDS:
                raise ValueError(
                    f'first: {kind!r} is no kind of file source, such as '
                    f'{" or ".join(map(repr, FILE_SOURCE_KINDS))}'
                )
            made: set[str] = set()
            for batch in batches:
                if (source := self.sources.get(batch.source)) is None:
                    raise ValueError(f'first[{kind!r}]: no row source {batch.source!r}')
                if source.reads is not None and source.reads not in made:
                    raise ValueError(
                        f'first[{kind!r}]: {batch.source} reads {source.reads}, '
                        'of which no batch is made before it'
                    )
                made.add(batch.spec.name)


def create_first(intake: Intake, batches: Sequence[FirstBatch]) -> None:
    """Make ``batches`` with the rows that are complete now, in order."""
    made: dict[str, str] = {}  # the label of the batch made of each spec
    for first in batches:
        reads = intake.sources[first.source].reads
        batch = intake.create(
            first.spec.name,
            title=first.title,
            source=first.source,
            follow=first.follow,
            parameter_columns=first.parameter_columns,
            upstream=None if reads is None else made[reads],
        )
        made[first.spec.name] = batch.label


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
