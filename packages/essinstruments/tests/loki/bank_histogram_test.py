# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The bank histogram, a stand-in for raw files of ESS, on files laid out as they
are: ``entry/instrument/loki_detector_<bank>/detector_events``.
"""

import dataclasses
from pathlib import Path

import h5py
import pytest
import scipp as sc
from ess.batch import (
    FirstBatch,
    Header,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    open_workspace,
)
from ess.batch.export import exports_root
from ess.batch.web import create_app, pages_of
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.bindings import bank_histogram_binding
from ess.instruments.loki.specs import BANK_HISTOGRAM, BankHistogramParams
from fastapi.testclient import TestClient

from ess.apps.folder import write_files_table


def write_run(path: Path, offsets: dict[int, list[float]]) -> Path:
    """A raw file with the events of each bank at the offsets given, in ns."""
    with h5py.File(path, 'w') as f:
        for bank, values in offsets.items():
            events = f.create_group(
                f'entry/instrument/loki_detector_{bank}/detector_events'
            )
            data = events.create_dataset('event_time_offset', data=values)
            data.attrs['units'] = 'ns'
    return path


def test_counts_the_events_of_one_bank_by_time_of_arrival(tmp_path: Path) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: [5.0], 1: [0.0, 1.0, 3.0, 4.0]})

    histogram = bank_histogram_binding.compute(
        BankHistogramParams(run=run, bank=1, bins=2)
    ).histogram

    assert sc.identical(
        histogram,
        sc.DataArray(
            sc.array(
                dims=['event_time_offset'],
                values=[2.0, 2.0],
                variances=[2.0, 2.0],
                unit='counts',
            ),
            coords={
                'event_time_offset': sc.array(
                    dims=['event_time_offset'], values=[0.0, 2.0, 4.0], unit='ns'
                )
            },
        ),
    )


def test_refuses_a_bank_that_the_file_lacks_or_without_events(tmp_path: Path) -> None:
    run = write_run(tmp_path / 'run.hdf', {0: []})

    with pytest.raises(ValueError, match='has no entry/instrument/loki_detector_1'):
        bank_histogram_binding.compute(BankHistogramParams(run=run, bank=1))
    with pytest.raises(ValueError, match=r'bank 0 of run\.hdf holds no events'):
        bank_histogram_binding.compute(BankHistogramParams(run=run, bank=0))


def test_a_batch_of_the_runs_with_the_bank_histogram_draws_a_histogram_per_run(
    tmp_path: Path,
) -> None:
    header = WorkspaceHeader(Header('Runs'))
    folder = create_workspace(tmp_path, 'runs', header)
    (folder / 'raw').mkdir()
    for r in (1, 2):
        write_run(folder / 'raw' / f'{r}.hdf', {0: [1.0, 2.0, 3.0 * r]})
    write_files_table(
        folder, [{'file': f'raw/{r}.hdf', 'run': r, 'kind': 'raw'} for r in (1, 2)]
    )
    first = FirstBatch(source='runs', spec=BANK_HISTOGRAM, title='Runs')
    histograms = dataclasses.replace(LOKI, first={'local': [first]})
    bound = histograms.bind(exports=exports_root(folder))
    client, definitions = open_workspace(
        folder, header, bound.bindings, allowed=file_sources(['local'])
    )
    with client:
        pages = pages_of(histograms, client, definitions, header, bound)
        app = create_app(pages)
        manager = pages.intake.manager
        (label,) = manager.headers()
        spec = manager.batch(label).spec
        http = TestClient(app, base_url=f'http://testserver/batches/{label}/')
        http.post('/api/reduce', json={'which': 'remaining'})
        client.wait(client.records())
        state = http.get('/api/state').json()
        plot = http.post('/api/plot', json={}).json()

    assert spec == BANK_HISTOGRAM
    assert [r['status'] for r in state['rows']] == ['done', 'done']
    (figure,) = plot['figures']
    assert [curve['name'] for curve in figure['data']] == ['1', '2']
