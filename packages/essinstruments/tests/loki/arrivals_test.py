# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The runs that arrive in the LoKI demo, and its page on real workflows."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from ess.batch import (
    CorrectedFiles,
    FolderDefinitions,
    Header,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    open_workspace,
)
from ess.batch.web import create_app
from ess.instruments.loki.arrivals import (
    EXPERIMENT,
    FIRST_RUN,
    Instrument,
    arrivals,
    pages,
)
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.files import read_metadata
from fastapi.testclient import TestClient

from ess.apps import Client

ONE_BANK = ['loki_detector_0']
HEADER = WorkspaceHeader(Header('Arrivals'))


def opened(folder: Path) -> tuple[Client, CorrectedFiles, FolderDefinitions]:
    """The local workspace in ``folder``, opened with LoKI's bindings."""
    return open_workspace(folder, HEADER, BINDINGS, allowed=file_sources(['local']))


def test_the_experiment_comes_again_with_its_samples_numbered() -> None:
    plan = arrivals(len(EXPERIMENT) + 2)

    assert plan[: len(EXPERIMENT)] == list(EXPERIMENT)
    assert plan[len(EXPERIMENT) :] == [
        ('AgBeh #2', 'sample', 5),
        ('AgBeh #2', 'transmission', 5),
    ]


@pytest.fixture
def page(tmp_path: Path) -> Iterator[tuple[TestClient, Instrument, Client]]:
    folder = create_workspace(tmp_path, 'arrivals', HEADER)
    instrument = Instrument(folder)
    client, files, definitions = opened(folder)
    with client:
        made = pages(
            client, files, definitions, instrument, banks=ONE_BANK, follow=True
        )
        app = create_app(made)
        page = TestClient(app).get('/').url
        yield TestClient(app, base_url=str(page)), instrument, client


def rows(state: dict[str, Any]) -> dict[str, str]:
    return {row['name']: row['status'] for row in state['rows']}


@pytest.mark.real_data
def test_a_sample_whose_runs_arrived_is_added_and_reduced_by_a_step_of_follow(
    page: tuple[TestClient, Instrument, Client],
) -> None:
    http, instrument, client = page
    plan = [(role, sample, pulses) for sample, role, pulses in arrivals(4)]
    made = http.app.state.pages  # type: ignore[attr-defined]
    for arrival in plan[:3]:
        instrument.measure(*arrival)

    relisted = http.post('/api/relist').json()
    made.tick()
    client.wait(client.records())
    first = http.get('/api/state').json()
    instrument.measure(*plan[3])
    made.tick()
    client.wait(client.records())

    assert rows(relisted) == {}
    assert rows(first) == {'AgBeh': 'done'}
    assert rows(http.get('/api/state').json()) == {
        'AgBeh': 'done',
        'porous silica': 'done',
    }


@pytest.mark.real_data
def test_the_page_lists_the_can_done_and_a_sample_run_minus_the_can(
    page: tuple[TestClient, Instrument, Client],
) -> None:
    http, instrument, client = page
    for sample, role, pulses in arrivals(2):
        instrument.measure(role, sample, pulses)
    run = str(instrument.next_run - 2)
    made = http.app.state.pages  # type: ignore[attr-defined]
    made.tick()
    client.wait(client.records())
    labels = {b.title: b.label for b in made.batches().rows}
    cans = TestClient(http.app, base_url=f'http://testserver/batches/{labels["Cans"]}/')
    (sample,) = client.records(label=labels['Sample runs'])
    result = client.output(sample, 'iofq')

    assert rows(cans.get('/api/state').json()) == {'empty can': 'done'}
    assert rows(http.get('/api/state').json()) == {'AgBeh': 'done'}
    values = result.intensity.values
    assert (np.isfinite(values) & (values != 0)).any()
    assert result.background_run == str(FIRST_RUN)
    assert result.run == run
    assert read_metadata(instrument.directory / 'raw' / f'{run}.nxs')['run'] == run
