# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Copies of a raw file of LoKI with the events of fewer pulses, for demos and tests.

A copy holds the events of each detector bank, and every other field as an HDF5
external link to the source file. The geometry of the banks is almost all of
the 148 MB of esssans' test file, so a copy is small.
"""

from pathlib import Path

import h5py
import numpy as np

from .specs import BANKS

_EVENT_FIELDS = frozenset(
    {
        'event_id',
        'event_index',
        'event_time_offset',
        'event_time_zero',
        'cue_index',
        'cue_timestamp_zero',
    }
)


def copy_run(
    source: Path, target: Path, *, pulses: int, run: str | None = None
) -> None:
    """
    Writes a copy of the raw file ``source`` with the events of the first
    ``pulses`` pulses of each detector bank to ``target``.

    With ``pulses`` equal to the pulses of ``source``, the copy holds every
    event. The monitors keep all their events. With ``run``, the copy has
    ``run`` as its ``entry_identifier`` and no ``entry_identifier_uuid``, so
    that a file source tells it from ``source``. Without ``run``, the copy has
    the identifiers of ``source``.

    Every field other than the events of the banks and the identifiers is an
    HDF5 external link to ``source``. So the copy is readable only while
    ``source`` stays where it is.

    Raises
    ------
    FileExistsError
        If ``target`` exists.
    ValueError
        If ``pulses`` is not from 0 to the pulses of ``source``, or if the event
        data of a bank has cues or fields that this function does not know.
        ``target`` is not written then.
    """
    source = Path(source).absolute()
    # The copies link into source, and ess.reduce opens files with SWMR, which
    # HDF5 passes on through the links. HDF5 refuses to open one file with two
    # SWMR flags in one process, so a copy made while a reduction reads another
    # copy must open source as the reduction does.
    with h5py.File(source, 'r', swmr=True) as raw:
        written: dict[str, np.ndarray | str | None] = {}  # by path in the file
        for bank in BANKS:
            written |= _kept_events(raw[f'entry/instrument/{bank}/data'], pulses)
        if run is not None:
            written['/entry/entry_identifier'] = run
            written['/entry/entry_identifier_uuid'] = None
        copy = h5py.File(target, 'w-')
        try:
            with copy:
                _copy(raw, copy, str(source), written)
        except BaseException:
            Path(target).unlink()
            raise


def _kept_events(events: h5py.Group, pulses: int) -> dict[str, np.ndarray]:
    """The fields of ``events`` that change, with the events of ``pulses`` pulses."""
    where = f'{events.file.filename}, {events.name}'
    if set(events) != _EVENT_FIELDS or events['cue_index'].size:
        raise ValueError(
            f'{where}: copy_run copies event data of the fields '
            f'{sorted(_EVENT_FIELDS)} without cues, not {sorted(events)}; '
            'copy another file'
        )
    index = events['event_index'][()]
    if not 0 <= pulses <= index.size:
        raise ValueError(
            f'{where} holds {index.size} pulses; give pulses from 0 to {index.size}, '
            f'not {pulses}'
        )
    kept = int(index[pulses]) if pulses < index.size else events['event_id'].size
    return {
        events['event_index'].name: np.minimum(index, kept),
        **{events[n].name: events[n][:kept] for n in ('event_id', 'event_time_offset')},
    }


def _copy(
    group: h5py.Group,
    copy: h5py.Group,
    source: str,
    written: dict[str, np.ndarray | str | None],
) -> None:
    """
    Copies ``group`` into ``copy``: each dataset in ``written`` with that value,
    or left out for ``None``, and every other one as an external link.
    """
    copy.attrs.update(group.attrs)
    for name, item in group.items():
        if isinstance(item, h5py.Group):
            _copy(item, copy.create_group(name), source, written)
        elif item.name not in written:
            copy[name] = h5py.ExternalLink(source, item.name)
        elif (value := written[item.name]) is not None:
            copy.create_dataset(name, data=value).attrs.update(item.attrs)
