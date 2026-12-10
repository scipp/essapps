# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""An export batch on the page of the demo, as the page shows any batch."""

import functools
from collections.abc import Iterator
from pathlib import Path
from typing import Any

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


def label_of(pages: Pages, title: str) -> str:
    (label,) = [
        label for label, h in pages.intake.manager.headers().items() if h.title == title
    ]
    return label


def chain(pages: Pages, label: str) -> dict[str, Any]:
    return state(opened(pages, label))['chain']


def test_an_export_batch_follows_its_batch_read_apart_from_the_levels(
    pages: Pages,
    catalogue: functools._lru_cache_wrapper,  # type: ignore[type-arg]
) -> None:
    label = label_of(pages, 'Runs')
    levels = chain_of(pages, label)
    contact = principal_investigator(catalogue('local'), 'local')
    files = create_export(pages.intake, label, 'files')
    sent = create_export(pages.intake, label, 'catalogue', contact=contact)

    shown = chain(pages, label)

    assert chain_of(pages, label) == levels
    assert [(e['label'], e['chip']) for e in shown['exports']] == [
        (files.label, 'Files export'),
        (sent.label, 'SciCat export'),
    ]
    assert chain_of(pages, sent.label) == ([[label]], [])
    assert chain(pages, sent.label)['shown']['chip'] == 'SciCat export'
    assert chain(pages, sent.label)['exports'] == []


def test_the_fork_of_the_chain_counts_no_export_batch(pages: Pages) -> None:
    label = label_of(pages, 'I(Q)')
    create_export(pages.intake, label, 'files')

    _, downstream = chain_of(pages, label)

    assert downstream == [[label_of(pages, 'Subtracted')]]


def test_two_files_exports_of_one_batch_show_their_titles(pages: Pages) -> None:
    label = label_of(pages, 'Runs')
    first = opened(pages, label).post('/api/exports', json={'method': 'files'})
    second = opened(pages, label).post('/api/exports', json={'method': 'files'})

    chips = [e['chip'] for e in chain(pages, label)['exports']]

    assert first.status_code == second.status_code == 200
    assert chips == ['Runs: files', 'Runs: files 2']
    assert chain(pages, second.json()['label'])['shown']['chip'] == 'Runs: files 2'


def test_the_chip_of_an_export_batch_counts_its_rows_exported(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')
    batch = create_export(pages.intake, label, 'files')
    client = pages.intake.manager.client
    keys = list(batch.table().index)
    client.wait(list(batch.reduce(keys[:1]).values()))

    (chip,) = chain(pages, label)['exports']

    assert chip['exported'] == [1, len(keys)]


def test_export_offers_files_and_scicat_where_a_catalogue_is_bound(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')
    plain = Pages(pages.intake)

    offered = state(opened(pages, label))['export_methods']
    without = state(opened(plain, label))['export_methods']

    assert offered == [
        {'method': 'files', 'title': 'Files on the server'},
        {'method': 'catalogue', 'title': 'SciCat'},
    ]
    assert [m['method'] for m in without] == ['files']
    refused = opened(plain, label).post('/api/exports', json={'method': 'catalogue'})
    assert refused.status_code == 422
    assert refused.json()['message'] == (
        'The batch was not made: Runs is not exported to SciCat here.'
    )


def test_a_batch_exported_to_scicat_is_not_offered_scicat_again(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')
    page = opened(pages, label)
    made = page.post('/api/exports', json={'method': 'catalogue'})

    offered = [m['method'] for m in state(page)['export_methods']]
    again = page.post('/api/exports', json={'method': 'catalogue'})

    assert made.status_code == 200
    assert offered == ['files']
    assert again.status_code == 422
    assert state(opened(pages, made.json()['label']))['export_methods'] == []


def test_an_export_batch_made_on_the_page_has_the_pi_as_owner_and_contact(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')

    made = opened(pages, label).post('/api/exports', json={'method': 'catalogue'})

    batch = pages.intake.manager.batch(made.json()['label'])
    assert pages.intake.manager.headers()[batch.label].title == 'Runs: SciCat'
    assert (batch.settings['owner'], batch.settings['contact_email']) == (
        'Ada Lovelace',
        'ada.lovelace@example.org',
    )
    assert state(opened(pages, batch.label))['settings_problem'] is None


def test_an_export_to_scicat_without_a_known_pi_starts_with_rejected_settings(
    pages: Pages,
) -> None:
    unknown = Pages(pages.intake, catalogue=demo.fake_catalogue('another'))
    label = label_of(pages, 'Runs')

    made = opened(unknown, label).post('/api/exports', json={'method': 'catalogue'})

    shown = state(opened(unknown, made.json()['label']))
    assert 'Owner' in shown['settings_problem']
    assert shown['action']['blocked']


def test_the_list_of_batches_states_the_export_method_of_each(pages: Pages) -> None:
    label = label_of(pages, 'Runs')
    batch = create_export(pages.intake, label, 'files')

    listed = {b.label: b.export for b in pages.batches().rows}

    assert listed[batch.label] == 'files'
    assert listed[label] is None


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
