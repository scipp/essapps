# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""An export batch on the page of the demo, as the page shows any batch."""

import functools
from collections.abc import Iterator
from pathlib import Path

import pytest
from ess.batch.export import create_export, exports_root, is_export_spec
from ess.batch.web import Pages, demo, pages_of
from fastapi.testclient import TestClient
from scitacean import ScicatCommError

from ess.apps import Client
from ess.apps.scicat import principal_investigator

from .web_test import chain_of, opened, state, statuses


@pytest.fixture
def catalogue() -> functools._lru_cache_wrapper:  # type: ignore[type-arg]
    """One fake SciCat per proposal, which the page and the exports share."""
    return functools.cache(demo.fake_catalogue)


@pytest.fixture
def pages(tmp_path: Path, catalogue: functools._lru_cache_wrapper) -> Iterator[Pages]:  # type: ignore[type-arg]
    """The pages of the demo with two samples, with the runs reduced."""
    client, definitions, header = demo.open_demo(
        tmp_path, samples=2, catalogue=catalogue
    )
    with client:
        made = pages_of(
            demo.DEMO_APP,
            client,
            definitions,
            header,
            catalogue=catalogue,
            exports=exports_root(tmp_path),
        )
        runs = page_of(made, 'Runs')
        reduce(runs, client)
        assert set(statuses(runs).values()) == {'done'}
        yield made


def page_of(pages: Pages, title: str) -> TestClient:
    headers = pages.intake.manager.headers()
    (label,) = [label for label, h in headers.items() if h.title == title]
    return opened(pages, label)


def reduce(http: TestClient, client: Client) -> None:
    answer = http.post('/api/reduce', json={'which': 'remaining'})
    assert answer.status_code == 200, answer.json()
    client.wait(client.records())


def test_the_new_batch_form_and_the_map_offer_no_export(pages: Pages) -> None:
    choices = pages.sources()
    specs = {s.name for c in choices for s in c.specs}
    nodes = {n.name for n in pages.map().nodes}

    assert not any(c.name and c.name.startswith('export-') for c in choices)
    assert specs == nodes == {'demo-run', 'demo-iofq', 'demo-subtract'}
    assert all(
        is_export_spec(s) is s.name.startswith('export-')
        for s in pages.intake.manager.specs()
    )


def test_an_export_batch_reduces_on_the_page_and_a_failed_upload_fails_its_row(
    pages: Pages,
    catalogue: functools._lru_cache_wrapper,  # type: ignore[type-arg]
) -> None:
    client = pages.intake.manager.client
    runs = pages.intake.manager.headers()
    (label,) = [label for label, h in runs.items() if h.title == 'Runs']
    contact = principal_investigator(catalogue(client.proposal), client.proposal)
    batch = create_export(pages.intake, label, 'catalogue', contact=contact)
    page = opened(pages, batch.label)
    keys = sorted(statuses(page))
    scicat = catalogue(client.proposal).client
    scicat.disabled['create_dataset_model'] = ScicatCommError('SciCat is down')
    first = page.post('/api/reduce', json={'which': 'selected', 'keys': keys[:1]})
    assert first.status_code == 200, first.json()
    client.wait(client.records())
    del scicat.disabled['create_dataset_model']

    failed = statuses(page)
    reduce(page, client)

    assert failed[keys[0]] == 'failed'
    assert set(statuses(page).values()) == {'done'}
    assert len(scicat.datasets) == len(keys)
    assert (
        page.post(
            '/api/reduce', json={'which': 'selected', 'keys': keys[:1]}
        ).status_code
        != 200
    )


def test_the_page_offers_no_row_of_an_export_to_the_catalogue_again(
    pages: Pages,
    catalogue: functools._lru_cache_wrapper,  # type: ignore[type-arg]
) -> None:
    client = pages.intake.manager.client
    runs = pages.intake.manager.headers()
    (label,) = [label for label, h in runs.items() if h.title == 'Runs']
    contact = principal_investigator(catalogue(client.proposal), client.proposal)
    batch = create_export(pages.intake, label, 'catalogue', contact=contact)
    page = opened(pages, batch.label)
    reduce(page, client)
    batch.settings = {**batch.settings, 'description': 'Changed.'}
    datasets = len(catalogue(client.proposal).client.datasets)

    shown = state(page)
    answers = [
        page.post('/api/reduce', json={'which': which}).json()
        for which in ('all', 'settings changed', 'remaining')
    ]
    cleared = page.post('/api/clear', json={'keys': []}).json()

    assert set(statuses(page).values()) == {'settings changed'}
    assert all(row['final'] for row in shown['rows'])
    action = shown['action']
    assert (action['remaining'], action['again'], action['settings_changed']) == (
        0,
        0,
        0,
    )
    assert all(a.get('notice', '') == '' for a in answers)
    assert len(catalogue(client.proposal).client.datasets) == datasets
    assert cleared['notice'].startswith('Nothing was cleared: a row of')


def test_an_export_batch_is_no_step_of_the_chain_downstream_of_its_batch_read(
    pages: Pages,
    catalogue: functools._lru_cache_wrapper,  # type: ignore[type-arg]
) -> None:
    client = pages.intake.manager.client
    runs = pages.intake.manager.headers()
    (label,) = [label for label, h in runs.items() if h.title == 'Runs']
    contact = principal_investigator(catalogue(client.proposal), client.proposal)
    files = create_export(pages.intake, label, 'files')
    sent = create_export(pages.intake, label, 'catalogue', contact=contact)

    _, placed = chain_of(pages, label)

    assert placed
    assert not {files.label, sent.label} & {n for u in placed.values() for n in u}
    assert chain_of(pages, sent.label) == ([[label]], {})


def test_an_export_batch_is_listed_under_its_batch_read_before_the_other_batches(
    pages: Pages,
) -> None:
    headers = pages.intake.manager.headers()
    (label,) = [label for label, h in headers.items() if h.title == 'Runs']
    files = create_export(pages.intake, label, 'files').label

    rows = state(page_of(pages, 'Runs'))['batches']

    assert [(b['label'], b['placed_under']) for b in rows][:2] == [
        (label, None),
        (files, label),
    ]
    assert [(b['title'], b['placed_under']) for b in rows][2:] == [
        ('I(Q)', label),
        ('Subtracted', rows[2]['label']),
    ]
    assert rows[1]['export'] == 'files'


def test_an_export_batch_is_in_no_menu_of_the_chain_and_has_none(
    pages: Pages,
) -> None:
    headers = pages.intake.manager.headers()
    (label,) = [label for label, h in headers.items() if h.title == 'I(Q)']
    files = create_export(pages.intake, label, 'files')
    create_export(pages.intake, label, 'files')

    shown = state(opened(pages, files.label))['chain']['shown']
    subtracted = state(page_of(pages, 'Subtracted'))['chain']['shown']

    assert (shown['placed_with'], subtracted['placed_with']) == ([], [])


def test_the_result_cell_of_an_export_batch_shows_the_key_of_the_row_read(
    pages: Pages,
) -> None:
    runs = pages.intake.manager.headers()
    (label,) = [label for label, h in runs.items() if h.title == 'Runs']
    batch = create_export(pages.intake, label, 'files')

    rows = state(opened(pages, batch.label))['rows']

    assert rows
    for row in rows:
        cell = row['cells']['result']
        assert cell['text'] == row['key']
        assert cell['full_text'].startswith(f"row {row['key']} of Runs: ")
