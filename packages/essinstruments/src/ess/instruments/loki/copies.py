# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Copies of a raw file of LoKI with the events of fewer pulses, for demos and tests.

A copy holds its own events, and every other field as an HDF5 external link to
the source file. The geometry of the banks is almost all of the 148 MB of
esssans' test file, so a copy is small. Its events are extendable datasets, as
the file writer writes them, since ``ess.reduce.nexus.merge`` appends only
extendable datasets.
"""

from collections.abc import Sequence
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
            written |= _identifiers(run)
        _write(raw, target, str(source), written)


def split_run(source: Path, targets: Sequence[Path], *, runs: Sequence[str]) -> None:
    """
    Writes the pulses of the raw file ``source``, split by time, to consecutive
    runs, one per file of ``targets``, with the run number of ``runs``.

    The runs hold the events of the detector banks and of the monitors, about the
    same number of pulses each, and the start and end time of their range of
    pulses. :class:`ess.reduce.nexus.merge.MergedRuns` merges them into a run with
    the events of ``source``. Every other field is an HDF5 external link to
    ``source``, as in :func:`copy_run`.

    While ``MergedRuns`` holds the runs open, it holds ``source`` open through the
    links, without SWMR. HDF5 then refuses to open ``source`` with SWMR, as
    :func:`copy_run` does, and as ``ess.reduce`` does through the links of other
    copies. So split a copy of ``source`` that nothing else reads.

    Raises
    ------
    FileExistsError
        If a file of ``targets`` exists.
    ValueError
        If ``runs`` and ``targets`` differ in length, if ``source`` has fewer
        pulses than ``targets``, or if its event data has cues or fields that
        :func:`copy_run` does not know. No file is written then.
    """
    if len(runs) != len(targets):
        raise ValueError(f'give a run for each of the {len(targets)} targets')
    if existing := [str(t) for t in targets if Path(t).exists()]:
        raise FileExistsError(', '.join(existing))
    source = Path(source).absolute()
    # Opened as copy_run does, for the same reason.
    with h5py.File(source, 'r', swmr=True) as raw:
        groups = _event_groups(raw)
        times = np.unique(np.concatenate([g['event_time_zero'][()] for g in groups]))
        if times.size < len(targets):
            raise ValueError(
                f'{source.name} holds {times.size} pulses, too few for '
                f'{len(targets)} runs'
            )
        # The time of the first pulse of each run after the first.
        firsts = times[
            np.linspace(0, times.size, len(targets), endpoint=False)[1:].astype(int)
        ]
        entry = raw['entry']
        bounds = [
            entry['start_time'].asstr()[()],
            *(_time(pulse) for pulse in firsts),
            entry['end_time'].asstr()[()],
        ]
        written: list[dict[str, np.ndarray | str | None]] = [{} for _ in targets]
        for group in groups:
            part = np.searchsorted(firsts, group['event_time_zero'][()], side='right')
            for i, fields in enumerate(written):
                fields |= _selected_events(group, part == i)
        for i, (target, fields) in enumerate(zip(targets, written, strict=True)):
            fields |= _identifiers(runs[i])
            fields |= {'/entry/start_time': bounds[i], '/entry/end_time': bounds[i + 1]}
            _write(raw, target, str(source), fields)


def _identifiers(run: str) -> dict[str, str | None]:
    return {'/entry/entry_identifier': run, '/entry/entry_identifier_uuid': None}


def _time(pulse: np.uint64) -> str:
    """A time in ns as a file states it: ``2026-11-16T07:00:47.952Z``."""
    return f'{np.datetime_as_string(np.datetime64(int(pulse), "ns"), unit="ms")}Z'


def _event_groups(raw: h5py.File) -> list[h5py.Group]:
    """The groups of class ``NXevent_data``."""
    groups = []

    def visit(_: str, obj: h5py.HLObject) -> None:
        if isinstance(obj, h5py.Group) and obj.attrs.get('NX_class') in (
            'NXevent_data',
            b'NXevent_data',
        ):
            groups.append(obj)

    raw.visititems(visit)
    return groups


def _selected_events(events: h5py.Group, selected: np.ndarray) -> dict[str, np.ndarray]:
    """The fields of ``events`` that change, with the events of the pulses selected."""
    _check_fields(events)
    index = events['event_index'][()]
    stops = np.append(index, events['event_id'].shape[0])[1:]
    counts = (stops - index)[selected]
    rows = np.concatenate(
        [
            np.arange(start, stop)
            for start, stop in zip(index[selected], stops[selected], strict=True)
        ]
        or [np.zeros(0, int)]
    )
    return {
        events['event_index'].name: np.cumsum(counts) - counts,
        events['event_time_zero'].name: events['event_time_zero'][()][selected],
        **{
            events[n].name: events[n][()][rows]
            for n in ('event_id', 'event_time_offset')
        },
    }


def _write(
    raw: h5py.File,
    target: Path,
    source: str,
    written: dict[str, np.ndarray | str | None],
) -> None:
    """Writes the copy of ``raw`` with ``written`` to ``target``, a new file."""
    copy = h5py.File(target, 'w-')
    try:
        with copy:
            _copy(raw, copy, source, written)
    except BaseException:
        Path(target).unlink()
        raise


def _check_fields(events: h5py.Group) -> None:
    if set(events) != _EVENT_FIELDS or events['cue_index'].size:
        raise ValueError(
            f'{events.file.filename}, {events.name}: copy_run copies event data of '
            f'the fields {sorted(_EVENT_FIELDS)} without cues, not '
            f'{sorted(events)}; copy another file'
        )


def _kept_events(events: h5py.Group, pulses: int) -> dict[str, np.ndarray]:
    """The fields of ``events`` that change, with the events of ``pulses`` pulses."""
    where = f'{events.file.filename}, {events.name}'
    _check_fields(events)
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
        elif isinstance(value := written[item.name], np.ndarray):
            copy.create_dataset(
                name, data=value, maxshape=(None, *value.shape[1:])
            ).attrs.update(item.attrs)
        elif value is not None:
            copy.create_dataset(name, data=value).attrs.update(item.attrs)
