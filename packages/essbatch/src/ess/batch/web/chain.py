# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The levels of a :class:`~.models.Chain`, from the batches that each batch reads."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping


def levels(
    label: str, reads: Mapping[str, Collection[str]]
) -> tuple[list[list[str]], list[list[str]]]:
    """
    The labels upstream and downstream of ``label``, by level, as
    :class:`~.models.Chain` holds them.

    ``reads`` holds the labels that each batch reads, by label, ``label``
    among them. A label read that is no key, such as that of a removed batch,
    reads nothing. Within a level, the labels are in the order of ``reads``,
    then those read that are no key.
    """
    readers: dict[str, list[str]] = defaultdict(list)
    for reader, read in reads.items():
        for name in read:
            readers[name].append(reader)
    order = dict.fromkeys([*reads, *(n for read in reads.values() for n in read)])
    rank = {name: i for i, name in enumerate(order)}

    def read_by(name: str) -> Collection[str]:
        return reads.get(name, ())

    up = _reached(label, read_by)
    down = _reached(label, lambda name: readers.get(name, ()))
    upstream = _by_level(up, lambda name: [n for n in read_by(name) if n in up], rank)
    # ``label`` is the one batch of level 0, whatever it reads.
    within = down | {label}
    downstream = _by_level(
        within,
        lambda name: [] if name == label else [n for n in read_by(name) if n in within],
        rank,
    )
    after = [[n for n in level if n != label] for level in downstream]
    return upstream, [level for level in after if level]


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
    """
    ``names`` by level: a name is one level after the last level of the names
    ``before`` it. A name that closes a cycle is not before the one it closes.
    """
    level: dict[str, int] = {}

    def level_of(name: str, path: frozenset[str]) -> int:
        if name not in level:
            inner = path | {name}
            level[name] = 1 + max(
                (level_of(n, inner) for n in before(name) if n not in inner),
                default=-1,
            )
        return level[name]

    for name in names:
        level_of(name, frozenset())
    grouped: list[list[str]] = [[] for _ in range(1 + max(level.values(), default=-1))]
    for name in sorted(names, key=rank.__getitem__):
        grouped[level[name]].append(name)
    return grouped
