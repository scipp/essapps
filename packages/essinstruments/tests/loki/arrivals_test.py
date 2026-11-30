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
    PULSES,
    Instrument,
    arrivals,
    settings,
)
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.files import read_metadata
from ess.instruments.loki.specs import IOFQ
from ess.instruments.loki.web import build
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
        given = settings(client, instrument, banks=ONE_BANK)
        app = create_app(build(client, files, definitions, settings=given, follow=True))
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
    pages = http.app.state.pages  # type: ignore[attr-defined]
    for arrival in plan[:3]:
        instrument.measure(*arrival)

    relisted = http.post('/api/relist').json()
    pages.tick()
    client.wait(client.records())
    first = http.get('/api/state').json()
    instrument.measure(*plan[3])
    pages.tick()
    client.wait(client.records())

    assert rows(relisted) == {}
    assert rows(first) == {'AgBeh': 'done'}
    assert rows(http.get('/api/state').json()) == {
        'AgBeh': 'done',
        'porous silica': 'done',
    }


@pytest.mark.real_data
def test_the_iofq_of_a_sample_minus_the_can_is_not_zero_and_has_the_samples_run(
    tmp_path: Path,
) -> None:
    instrument = Instrument(create_workspace(tmp_path, 'arrivals', HEADER))
    sample = instrument.measure('sample', 'water', PULSES)
    run = str(instrument.next_run - 1)
    with opened(instrument.directory)[0] as client:
        given = settings(client, instrument, banks=ONE_BANK)
        iofq = client.compute(
            IOFQ,
            params=given | {'run': sample, 'transmission': instrument.empty_beam},
        )
        result = client.output(iofq, 'iofq')
        (can,) = client.records(label='can')

    values = result.intensity.values
    assert (np.isfinite(values) & (values != 0)).any()
    assert given['background'] == can.ref('iofq')
    assert result.run == run
    assert read_metadata(instrument.directory / 'raw' / f'{run}.nxs')['run'] == run
