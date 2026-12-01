# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A made-up SANS experiment, for the demos of the batch page: the fake demo
:mod:`ess.batch.web.demo` and LoKI's :mod:`ess.instruments.loki.arrivals`.
Each demo writes the files of :func:`measurements` in its own format.

Two cans, D2O buffer and H2O buffer, and 22 samples, each in one of the cans.
A sample run holds particles of a size, whose scattering adds to that of its
can (:func:`scattering`). Three samples have no transmission run, and the
sample run of "Detector check" holds no events. The can H2O buffer arrives
after three samples in it.
"""

from __future__ import annotations

import itertools
from typing import Any, Literal, NamedTuple

import numpy as np

CANS = {
    # name: incoherent level in 1/cm, low-Q rise in 1/cm at Q = 0.01/Å
    'D2O buffer': (0.05, 0.002),
    'H2O buffer': (0.25, 0.004),
}
SAMPLES = (
    # name, particle radius in Å, contrast scale, can
    ('SDS 10 mM in D2O', 20, 0.6, 'D2O buffer'),
    ('SDS 50 mM in D2O', 21, 2.4, 'D2O buffer'),
    ('CTAB micelles', 26, 1.8, 'D2O buffer'),
    ('Silica 20 nm', 100, 40.0, 'H2O buffer'),
    ('Silica 50 nm', 250, 90.0, 'H2O buffer'),
    ('Polystyrene latex', 300, 120.0, 'H2O buffer'),
    ('Lysozyme 5 mg/ml', 16, 0.4, 'D2O buffer'),
    ('Lysozyme 10 mg/ml', 16, 0.8, 'D2O buffer'),
    ('BSA 20 mg/ml', 30, 1.5, 'D2O buffer'),
    ('Apoferritin', 60, 6.0, 'D2O buffer'),
    ('P123 at 25 °C', 45, 3.0, 'D2O buffer'),
    ('P123 at 40 °C', 70, 7.0, 'D2O buffer'),
    ('Pluronic F127', 55, 4.5, 'D2O buffer'),
    ('Gold nanoparticles 10 nm', 50, 12.0, 'H2O buffer'),
    ('DOPC liposomes', 150, 20.0, 'D2O buffer'),
    ('DPPC liposomes', 170, 24.0, 'D2O buffer'),
    ('Cellulose nanocrystals', 80, 9.0, 'H2O buffer'),
    ('Casein micelles', 120, 30.0, 'H2O buffer'),
    ('Water-in-oil microemulsion', 40, 5.0, 'D2O buffer'),
    ('PS-PI block copolymer', 90, 15.0, 'D2O buffer'),
    ('Nanodiscs MSP1D1', 45, 2.2, 'D2O buffer'),
    ('Detector check', 30, 1.0, 'H2O buffer'),
)
_NO_TRANSMISSION = {'SDS 50 mM in D2O', 'Apoferritin', 'Casein micelles'}
_NO_EVENTS = 'Detector check'
_LATE_CAN = 'H2O buffer'
_LATE_CAN_WITH = 7
"""The group in which the late can arrives: that of the seventh sample."""
_EVENTS = 2_000_000
FIRST_RUN = 60301
AT_START = 3
"""How many samples a demo whose runs arrive over time has at the start."""


class Run(NamedTuple):
    """A run of the experiment."""

    number: int
    content: dict[str, Any]
    """
    What the run measured. A sample run or a can run: the arguments of
    :func:`scattering`, and ``events``, the number of neutron events. A
    transmission run: ``transmission``, the fraction transmitted.
    """
    role: Literal['sample', 'transmission', 'background']
    sample: str
    """The name of its sample, or of the can."""
    can: int | None = None
    """For a sample run: the run number of its can."""


def measurements(samples: int = len(SAMPLES)) -> list[list[Run]]:
    """
    The runs in groups that arrive together: the can D2O buffer, then each of
    the first ``samples`` samples with its transmission run if it has one. The
    can H2O buffer arrives with the seventh sample, or with the last if there
    are fewer. A can has a transmission run. Beyond :data:`SAMPLES`, the
    samples repeat, named ``#2``, ``#3``...
    """

    def can(name: str) -> list[Run]:
        incoherent, rise = CANS[name]
        content = {'incoherent': incoherent, 'rise': rise, 'events': _EVENTS}
        return [
            Run(0, content, 'background', name),
            Run(0, {'transmission': 0.97}, 'transmission', name),
        ]

    can_of: dict[str, str] = {}
    planned = [can('D2O buffer')]
    for i in range(samples):
        kind, radius, scale, its_can = SAMPLES[i % len(SAMPLES)]
        repeat = i // len(SAMPLES)
        name = f'{kind} #{repeat + 1}' if repeat else kind
        can_of[name] = its_can
        incoherent, rise = CANS[its_can]
        content = {
            'radius': radius,
            'scale': scale,
            'incoherent': incoherent,
            'rise': rise,
            'events': 0 if kind == _NO_EVENTS else _EVENTS,
        }
        group = [Run(0, content, 'sample', name)]
        if kind not in _NO_TRANSMISSION:
            content = {'transmission': 0.95 - 0.01 * (i % 9)}
            group.append(Run(0, content, 'transmission', name))
        planned.append(group)
    late = min(_LATE_CAN_WITH, samples)
    planned[late] = can(_LATE_CAN) + planned[late]
    numbers = itertools.count(FIRST_RUN)
    groups = [[r._replace(number=next(numbers)) for r in group] for group in planned]
    cans = {r.sample: r.number for g in groups for r in g if r.role == 'background'}
    return [
        [
            r._replace(can=cans[can_of[r.sample]]) if r.role == 'sample' else r
            for r in group
        ]
        for group in groups
    ]


def _sphere(q: np.ndarray, radius: float) -> np.ndarray:
    x = q * radius
    return (3 * (np.sin(x) - x * np.cos(x)) / x**3) ** 2


def scattering(q: np.ndarray, content: dict[str, Any]) -> np.ndarray:
    """
    The I(Q) in 1/cm of a sample run or a can run without noise, from its
    :attr:`Run.content`: that of the can, plus the particles if it holds any.
    ``q`` is in 1/Å.
    """
    level = content['incoherent'] + content['rise'] * (0.01 / q) ** 2
    if 'radius' in content:
        level = level + content['scale'] * _sphere(q, content['radius'])
    return level
