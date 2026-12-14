# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The run summary, the spec of the batch of the runs, on files laid out as raw
files of ESS are: ``entry/instrument/loki_detector_<bank>/detector_events``.
"""

from pathlib import Path

import h5py
import numpy as np
import pytest
import scipp as sc
from ess.batch import (
    Header,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    open_workspace,
)
from ess.batch.export import exports_root
from ess.batch.web import create_app, pages_of
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.bindings import TIME_BINS, run_summary_binding
from ess.instruments.loki.specs import RUN_SUMMARY, RunSummaryParams
from ess.instruments.loki.views import VIEWS
from fastapi.testclient import TestClient

from ess.apps.folder import write_files_table

START = 1_700_000_000_000_000_000
"""The time of the first pulse, in ns since the epoch."""


def write_run(
    path: Path,
    pulses: dict[int, list[int]],
    *,
    seconds: float = 1.0,
    events: str = 'detector_events',
) -> Path:
    """
    A raw file with the events of each pulse of each bank, a pulse every
    ``seconds``, in the group ``events`` of class ``NXevent_data``.
    """
    with h5py.File(path, 'w') as f:
        for bank, per_pulse in pulses.items():
            group = f.create_group(f'entry/instrument/loki_detector_{bank}/{events}')
            group.attrs['NX_class'] = 'NXevent_data'
            zero = START + np.arange(len(per_pulse)) * int(seconds * 1e9)
            group.create_dataset('event_time_zero', data=zero).attrs['units'] = 'ns'
            group.create_dataset('event_index', data=np.cumsum([0, *per_pulse[:-1]]))
            group.create_dataset('event_id', data=np.ones(sum(per_pulse), dtype=int))
            offsets = group.create_dataset(
                'event_time_offset', data=np.zeros(sum(per_pulse))
            )
            offsets.attrs['units'] = 'ns'
    return path


def summary(run: Path) -> tuple[sc.DataArray, sc.DataArray | None]:
    outputs = run_summary_binding.compute(RunSummaryParams(run=run))
    return outputs.events_by_bank, outputs.events_by_time


def test_the_summary_counts_the_events_of_each_bank(tmp_path: Path) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [2, 3], 2: [0, 1], 1: [4, 0]})

    by_bank, _ = summary(run)

    assert sc.identical(
        by_bank,
        sc.DataArray(
            sc.array(dims=['bank'], values=[5.0, 4.0, 1.0], unit='counts'),
            coords={'bank': sc.array(dims=['bank'], values=[0, 1, 2], unit=None)},
        ),
    )


def test_the_events_over_the_run_are_those_of_each_pulse_summed_over_the_banks(
    tmp_path: Path,
) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [2, 3, 0, 1], 1: [4, 0, 0, 5]}, seconds=2)

    _, by_time = summary(run)

    assert by_time is not None
    assert by_time.coords['time'].unit == 's'
    assert by_time.unit == 'counts'
    # A bin per pulse, the last pulse 6 s after the first.
    assert by_time.coords['time'].values.tolist() == [0.0, 1.5, 3.0, 4.5, 6.0]
    assert by_time.values.tolist() == [6.0, 3.0, 0.0, 6.0]


def test_the_events_of_a_long_run_are_in_a_fixed_number_of_bins(
    tmp_path: Path,
) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [1] * 1000}, seconds=0.1)

    _, by_time = summary(run)

    assert by_time is not None
    assert by_time.sizes == {'time': TIME_BINS}
    assert by_time.sum().value == 1000


def test_a_bank_is_found_by_the_class_of_its_events_whatever_their_name(
    tmp_path: Path,
) -> None:
    run = write_run(tmp_path / 'run.hdf', {3: [2, 1]}, events='events_of_bank_3')

    by_bank, by_time = summary(run)

    assert by_bank.coords['bank'].values.tolist() == [3]
    assert by_bank.values.tolist() == [3.0]
    assert by_time is not None


def test_the_summary_reads_no_event(tmp_path: Path) -> None:
    run = tmp_path / 'run.hdf'
    with h5py.File(run, 'w') as f:
        group = f.create_group('entry/instrument/loki_detector_0/detector_events')
        # Ten billion events, never written: reading them would not fit in memory.
        group.create_dataset('event_id', shape=(10**10,), dtype='int32', chunks=True)

    by_bank, _ = summary(run)

    assert by_bank.values.tolist() == [1e10]


def test_a_file_without_the_time_of_each_pulse_has_no_events_over_the_run(
    tmp_path: Path,
) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [2, 3], 1: [1]})
    with h5py.File(run, 'a') as f:
        del f['entry/instrument/loki_detector_1/detector_events/event_index']
    outputs = run_summary_binding.compute(RunSummaryParams(run=run))
    (view,) = (v for v in VIEWS[RUN_SUMMARY.name] if v.title == 'Events over the run')

    assert outputs.events_by_bank.values.tolist() == [5.0, 1.0]
    assert outputs.events_by_time is None
    with pytest.raises(ValueError, match='event_index or event_time_zero is missing'):
        view.function(outputs)


def test_a_bank_without_one_time_per_pulse_has_no_events_over_the_run(
    tmp_path: Path,
) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [2, 3], 1: [1, 4]})
    with h5py.File(run, 'a') as f:
        events = f['entry/instrument/loki_detector_1/detector_events']
        del events['event_time_zero']
        events.create_dataset('event_time_zero', data=[START]).attrs['units'] = 'ns'

    by_bank, by_time = summary(run)

    assert by_bank.values.tolist() == [5.0, 5.0]
    assert by_time is None


@pytest.mark.parametrize(
    'layout',
    [
        {},
        {'entry/instrument/monitor_1/monitor_events/event_id': [1, 2]},
        {'entry/instrument/loki_detector_0/detector_events/event_index': [0]},
    ],
    ids=['empty', 'a monitor only', 'a bank without a dataset per event'],
)
def test_a_file_without_a_detector_bank_with_events_is_refused(
    tmp_path: Path, layout: dict[str, list[int]]
) -> None:
    run = tmp_path / 'run.hdf'
    with h5py.File(run, 'w') as f:
        f.create_group('entry/instrument')
        for path, values in layout.items():
            f.create_dataset(path, data=values)

    with pytest.raises(ValueError, match=r'run\.hdf has no detector bank with events'):
        summary(run)


def test_the_batch_runs_of_a_new_workspace_draws_the_events_of_each_run(
    tmp_path: Path,
) -> None:
    header = WorkspaceHeader(Header('Runs'))
    folder = create_workspace(tmp_path, 'runs', header)
    (folder / 'raw').mkdir()
    for r in (1, 2):
        write_run(folder / 'raw' / f'{r}.hdf', {0: [r, 1], 1: [2, 2 * r]})
    write_files_table(
        folder, [{'file': f'raw/{r}.hdf', 'run': r, 'kind': 'raw'} for r in (1, 2)]
    )
    bound = LOKI.bind(exports=exports_root(folder))
    client, definitions = open_workspace(
        folder, header, bound.bindings, allowed=file_sources(['local'])
    )
    with client:
        pages = pages_of(LOKI, client, definitions, header, bound)
        (label,) = [b.label for b in pages.batches().rows if b.title == 'Runs']
        app = create_app(pages)
        http = TestClient(app, base_url=f'http://testserver/batches/{label}/')
        http.post('/api/reduce', json={'which': 'remaining'})
        client.wait(client.records())
        state = http.get('/api/state').json()
        drawn = {
            view.title: http.post('/api/plot', json={'view': view.title}).json()
            for view in VIEWS[RUN_SUMMARY.name]
        }

    assert [r['status'] for r in state['rows']] == ['done', 'done']
    for plot in drawn.values():
        (figure,) = plot['figures']
        assert [curve['name'] for curve in figure['data']] == ['1', '2']
