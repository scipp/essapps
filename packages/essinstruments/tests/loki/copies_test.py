# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
import threading
from pathlib import Path

import h5py
import numpy as np
import pytest
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.files import read_metadata
from ess.instruments.loki.specs import BANKS


def events(path: Path, bank: str) -> dict[str, np.ndarray]:
    with h5py.File(path) as f:
        data = f[f'entry/instrument/{bank}/data']
        return {name: data[name][()] for name in ('event_index', 'event_id')}


@pytest.mark.parametrize('pulses', [0, 2])
def test_a_copy_holds_the_events_of_the_first_pulses_and_its_own_run(
    coda_file: Path, tmp_path: Path, pulses: int
) -> None:
    copy = tmp_path / 'copy.hdf'

    copy_run(coda_file, copy, pulses=pulses, run='7')

    for bank in BANKS:
        raw, copied = events(coda_file, bank), events(copy, bank)
        kept = raw['event_index'][pulses]
        assert np.array_equal(
            copied['event_index'], np.minimum(raw['event_index'], kept)
        )
        assert np.array_equal(copied['event_id'], raw['event_id'][:kept])
    source = read_metadata(coda_file)
    del source['pid']  # formed from the identifier that the copy lacks
    assert read_metadata(copy) == source | {'run': '7'}
    assert copy.stat().st_size < 5e6  # the source is 148 MB


def test_a_reduction_reads_a_copy_while_another_copy_is_made(
    coda_file: Path, tmp_path: Path
) -> None:
    copy_run(coda_file, tmp_path / 'read.hdf', pulses=1)
    copying = threading.Thread(
        target=lambda: [
            copy_run(coda_file, tmp_path / f'{i}.hdf', pulses=1) for i in range(3)
        ]
    )
    unread: set[str] = set()
    copying.start()
    while copying.is_alive():
        # As ess.reduce reads: with SWMR, and through the copy's links into the
        # source, which copy_run holds open.
        with h5py.File(tmp_path / 'read.hdf', 'r', swmr=True) as read:
            unread |= {name for name, child in read['entry'].items() if child is None}
    copying.join()
    assert not unread


def test_a_copy_of_every_pulse_without_run_is_the_source_by_its_metadata(
    coda_file: Path, tmp_path: Path
) -> None:
    copy = tmp_path / 'copy.hdf'

    copy_run(coda_file, copy, pulses=5)

    for bank in BANKS:
        raw, copied = events(coda_file, bank), events(copy, bank)
        assert all(np.array_equal(copied[n], raw[n]) for n in raw)
    assert read_metadata(copy) == read_metadata(coda_file)


@pytest.mark.parametrize('pulses', [-1, 6])
def test_pulses_that_the_source_lacks_raise_and_write_no_file(
    coda_file: Path, tmp_path: Path, pulses: int
) -> None:
    with pytest.raises(ValueError, match='holds 5 pulses; give pulses from 0 to 5'):
        copy_run(coda_file, tmp_path / 'copy.hdf', pulses=pulses)
    assert list(tmp_path.iterdir()) == []


def test_event_data_with_a_field_that_copy_run_does_not_know_raises(
    coda_file: Path, tmp_path: Path
) -> None:
    source = tmp_path / 'source.hdf'
    copy_run(coda_file, source, pulses=5)
    with h5py.File(source, 'r+') as f:
        f['entry/instrument/loki_detector_3/data/event_weight'] = [1.0]

    with pytest.raises(ValueError, match='loki_detector_3/data: copy_run copies'):
        copy_run(source, tmp_path / 'copy.hdf', pulses=1)
    assert not (tmp_path / 'copy.hdf').exists()


def test_a_copy_does_not_overwrite_a_file(coda_file: Path, tmp_path: Path) -> None:
    target = tmp_path / 'copy.hdf'
    target.write_text('a file')

    with pytest.raises(FileExistsError):
        copy_run(coda_file, target, pulses=1)
    assert target.read_text() == 'a file'


def pulses(path: Path) -> dict[str, dict[int, np.ndarray]]:
    """The event ids of each pulse, by the time of the pulse, of each event group."""
    found = {}
    with h5py.File(path) as f:
        for name in (
            *(f'entry/instrument/{bank}/data' for bank in BANKS),
            *(f'entry/instrument/beam_monitor_m{i}/data' for i in range(5)),
        ):
            data = f[name]
            index, ids = data['event_index'][()], data['event_id'][()]
            stops = np.append(index, ids.size)[1:]
            found[name] = {
                int(time): ids[start:stop]
                for time, start, stop in zip(
                    data['event_time_zero'][()], index, stops, strict=True
                )
            }
    return found


def test_the_runs_of_a_split_hold_the_pulses_of_the_source_one_run_after_the_other(
    coda_file: Path, halves: list[Path]
) -> None:
    source = pulses(coda_file)
    first, second = map(pulses, halves)

    for name, by_time in source.items():
        assert first[name].keys().isdisjoint(second[name].keys())
        assert max(first[name], default=0) < min(second[name], default=2**64)
        split = first[name] | second[name]
        assert split.keys() == by_time.keys()
        assert all(np.array_equal(split[t], ids) for t, ids in by_time.items())
    assert sum(map(len, first.values())) > 0
    assert sum(map(len, second.values())) > 0
    with h5py.File(halves[0]) as a, h5py.File(halves[1]) as b:
        assert a['entry/end_time'][()] == b['entry/start_time'][()]
        assert a['entry/entry_identifier'].asstr()[()] == '4'
        assert b['entry/entry_identifier'].asstr()[()] == '5'
