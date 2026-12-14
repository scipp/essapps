# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The runs that arrive in the LoKI demo, and its page on real workflows."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from ess.batch import (
    Bound,
    FolderDefinitions,
    Header,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    open_workspace,
)
from ess.batch.demo_experiment import measurements
from ess.batch.export import exports_root
from ess.batch.web import create_app
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.arrivals import Instrument, pages
from ess.instruments.loki.files import read_metadata
from fastapi.testclient import TestClient

from ess.apps import Client

ONE_BANK = ['loki_detector_0']
HEADER = WorkspaceHeader(Header('Arrivals'))
CAN, SAMPLE = measurements(2)[:2]
"""The runs of the can D2O buffer, and those of a sample in it."""


def opened(folder: Path) -> tuple[Client, FolderDefinitions, Bound]:
    """The local workspace in ``folder``, opened with LoKI bound to it."""
    bound = LOKI.bind(exports=exports_root(folder))
    client, definitions = open_workspace(
        folder, HEADER, bound.bindings, allowed=file_sources(['local'])
    )
    return client, definitions, bound


@pytest.fixture
def page(tmp_path: Path) -> Iterator[tuple[TestClient, Instrument, Client]]:
    folder = create_workspace(tmp_path, 'arrivals', HEADER)
    instrument = Instrument(folder)
    instrument.measure(CAN)
    client, definitions, bound = opened(folder)
    with client:
        made = pages(
            client,
            definitions,
            HEADER,
            bound,
            instrument,
            banks=ONE_BANK,
            follow=True,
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
    made = http.app.state.pages  # type: ignore[attr-defined]
    iofq = page_of(http, 'I(Q)')
    instrument.measure(SAMPLE)

    relisted = iofq.post('/api/relist').json()
    made.tick()
    client.wait(client.records())

    assert rows(relisted) == {'D2O buffer': 'ready'}
    assert rows(iofq.get('/api/state').json()) == {
        'D2O buffer': 'done',
        'SDS 10 mM in D2O': 'done',
    }


@pytest.mark.real_data
def test_a_sample_run_minus_the_can_is_added_by_the_step_after_its_iofq_is_done(
    page: tuple[TestClient, Instrument, Client],
) -> None:
    http, instrument, client = page
    instrument.measure(SAMPLE)
    made = http.app.state.pages  # type: ignore[attr-defined]
    subtracted = page_of(http, 'Subtracted')

    made.tick()
    client.wait(client.records())
    after_one = rows(subtracted.get('/api/state').json())
    made.tick()
    client.wait(client.records())
    (record,) = client.records(label=label_of(http, 'Subtracted'))
    result = client.output(record, 'iofq')

    sample = SAMPLE[0]
    assert after_one == {}
    assert rows(subtracted.get('/api/state').json()) == {'SDS 10 mM in D2O': 'done'}
    values = result.intensity.values
    assert (np.isfinite(values) & (values != 0)).any()
    assert result.background_run == str(CAN[0].number)
    assert result.run == str(sample.number)
    path = instrument.directory / 'raw' / f'{sample.number}.nxs'
    assert read_metadata(path)['run'] == str(sample.number)
