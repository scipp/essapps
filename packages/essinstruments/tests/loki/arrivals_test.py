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
            client, files, definitions, HEADER, instrument, banks=ONE_BANK, follow=True
        )
        yield TestClient(create_app(made)), instrument, client


def rows(state: dict[str, Any]) -> dict[str, str]:
    return {row['name']: row['status'] for row in state['rows']}


def label_of(http: TestClient, title: str) -> str:
    """The label of the batch ``title``."""
    made = http.app.state.pages  # type: ignore[attr-defined]
    (label,) = [b.label for b in made.batches().rows if b.title == title]
    return label


def page_of(http: TestClient, title: str) -> TestClient:
    """The page of the batch ``title``."""
    base_url = f'http://testserver/batches/{label_of(http, title)}/'
    return TestClient(http.app, base_url=base_url)


@pytest.mark.real_data
def test_a_sample_whose_runs_arrived_is_added_and_reduced_by_a_step_of_follow(
    page: tuple[TestClient, Instrument, Client],
) -> None:
    http, instrument, client = page
    plan = [(role, sample, pulses) for sample, role, pulses in arrivals(4)]
    made = http.app.state.pages  # type: ignore[attr-defined]
    iofq = page_of(http, 'I(Q)')
    for arrival in plan[:3]:
        instrument.measure(*arrival)

    relisted = iofq.post('/api/relist').json()
    made.tick()
    client.wait(client.records())
    first = iofq.get('/api/state').json()
    instrument.measure(*plan[3])
    made.tick()
    client.wait(client.records())

    assert rows(relisted) == {'empty can': 'ready'}
    assert rows(first) == {'empty can': 'done', 'AgBeh': 'done'}
    assert rows(iofq.get('/api/state').json()) == {
        'empty can': 'done',
        'AgBeh': 'done',
        'porous silica': 'done',
    }


@pytest.mark.real_data
def test_a_sample_run_minus_the_can_is_added_by_the_step_after_its_iofq_is_done(
    page: tuple[TestClient, Instrument, Client],
) -> None:
    http, instrument, client = page
    for sample, role, pulses in arrivals(2):
        instrument.measure(role, sample, pulses)
    run = str(instrument.next_run - 2)
    made = http.app.state.pages  # type: ignore[attr-defined]
    subtracted = page_of(http, 'Subtracted')

    made.tick()
    client.wait(client.records())
    after_one = rows(subtracted.get('/api/state').json())
    made.tick()
    client.wait(client.records())
    (record,) = client.records(label=label_of(http, 'Subtracted'))
    result = client.output(record, 'iofq')

    assert after_one == {}
    assert rows(subtracted.get('/api/state').json()) == {'AgBeh': 'done'}
    values = result.intensity.values
    assert (np.isfinite(values) & (values != 0)).any()
    assert result.background_run == str(FIRST_RUN)
    assert result.run == run
    assert read_metadata(instrument.directory / 'raw' / f'{run}.nxs')['run'] == run
