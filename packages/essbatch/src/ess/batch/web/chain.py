# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The levels of a :class:`~.models.Chain`, and the batch that each batch is
placed under, from the batches that each batch reads. The rules:
``web/README.md``, "The browser".
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping


def levels(label: str, reads: Mapping[str, Collection[str]]) -> list[list[str]]:
    """
    The labels upstream of ``label``, by level, as :class:`~.models.Chain`
    holds them.

    ``reads`` holds the labels that each batch reads, by label, ``label``
    among them. A label that is read and is not a key of ``reads``, such as
    that of a removed batch, reads nothing. Within a level, the labels are in
    the order of ``reads``, then the labels read that are not keys.
    """
    order = dict.fromkeys([*reads, *(n for read in reads.values() for n in read)])
    rank = {name: i for i, name in enumerate(order)}

    def read_by(name: str) -> Collection[str]:
        return reads.get(name, ())

    up = _reached(label, read_by)
    return _by_level(up, lambda name: [n for n in read_by(name) if n in up], rank)


def placed_under(reads: Mapping[str, Collection[str]]) -> dict[str, str | None]:
    """
    The label of the batch that each batch of ``reads`` is placed under, by
    label; ``None`` for a batch placed under none.

    ``reads`` is as for :func:`levels`::

        placed_under({'runs': [], 'iofq': ['runs'], 'sub': ['runs', 'iofq']})
        # {'runs': None, 'iofq': 'runs', 'sub': 'iofq'}
    """
    placed: dict[str, str | None] = {}
    for label, read in reads.items():
        level = {
            name: i for i, names in enumerate(levels(label, reads)) for name in names
        }
        batches = [name for name in read if name in reads and name in level]
        # max() returns the first of equal levels: the first in ``read``.
        placed[label] = max(batches, key=level.__getitem__, default=None)
    # Two batches that read each other are each placed under the other. The
    # first of them in ``reads`` is placed under none, so that the list holds
    # every batch.
    for label in placed:
        seen = {label}
        above = placed[label]
        while above is not None and above not in seen:
            seen.add(above)
            above = placed[above]
        if above == label:
            placed[label] = None
    return placed


def placed_together(placed: Mapping[str, str | None]) -> dict[str | None, list[str]]:
    """
    The labels placed under each label, in the order of ``placed``; under
    ``None``, those placed under none. ``placed`` is as :func:`placed_under`
    returns it.
    """
    together: dict[str | None, list[str]] = {}
    for label, above in placed.items():
        together.setdefault(above, []).append(label)
    return together


def in_list_order(placed: Mapping[str, str | None]) -> list[str]:
    """
    The labels of ``placed``, each followed by those placed under it, depth
    first, in the order of ``placed`` among those placed under one batch.
    """
    together = placed_together(placed)
    listed: list[str] = []

    def add(label: str) -> None:
        listed.append(label)
        for below in together.get(label, ()):
            add(below)

    for label in together.get(None, ()):
        add(label)
    return listed


def placed_downstream(
    label: str, placed: Mapping[str, str | None]
) -> dict[str, list[str]]:
    """
    The labels placed under ``label``, and under each of them in turn, by the
    label that they are placed under, in the order of ``placed``; a label
    with none placed under it is no key::

        placed_downstream('runs', {'runs': None, 'iofq': 'runs', 'sub': 'iofq'})
        # {'runs': ['iofq'], 'iofq': ['sub']}
    """
    together = placed_together(placed)
    downstream: dict[str, list[str]] = {}
    todo = [label]
    while todo:
        if under := together.get(above := todo.pop()):
            downstream[above] = under
            todo.extend(under)
    return downstream


def _reached(start: str, next_of: Callable[[str], Iterable[str]]) -> set[str]:
    """The names reached from ``start`` by ``next_of``, without ``start``."""
    reached: set[str] = set()
    todo = [start]
    while todo:
        for name in next_of(todo.pop()):
            if name != start and name not in reached:
                reached.add(name)
                todo.append(name)
    return reached


def _by_level(
    names: Collection[str],
    before: Callable[[str], Iterable[str]],
    rank: Mapping[str, int],
) -> list[list[str]]:
    """``names`` by level; the rule is in ``web/README.md``, "The browser"."""
    level: dict[str, int] = {}

    def level_of(name: str, path: frozenset[str]) -> int:
        if name not in level:
            inner = path | {name}
            level[name] = 1 + max(
                (level_of(n, inner) for n in before(name) if n not in inner),
                default=-1,
            )
        return level[name]

    ranked = sorted(names, key=rank.__getitem__)
    for name in ranked:
        level_of(name, frozenset())
    grouped: list[list[str]] = [[] for _ in range(1 + max(level.values(), default=-1))]
    for name in ranked:
        grouped[level[name]].append(name)
    return grouped
