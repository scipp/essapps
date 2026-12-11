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

    assert set(statuses(page).values()) == {'done'}
    assert all(row['final'] for row in shown['rows'])
    action = shown['action']
    assert (action['remaining'], action['again'], action['settings_changed']) == (
        0,
        0,
        0,
    )
    assert all(a.get('notice', '') == '' for a in answers)
    assert len(catalogue(client.proposal).client.datasets) == datasets
    assert cleared['notice'] == (
        'Nothing was cleared: its outputs are the datasets it exported, which stay '
        'in SciCat.'
    )


def test_clear_outputs_on_a_files_export_says_why_nothing_was_cleared(
    pages: Pages,
) -> None:
    batch = create_export(pages.intake, label_of(pages, 'Runs'), 'files')
    page = opened(pages, batch.label)
    reduce(page, pages.intake.manager.client)

    cleared = page.post('/api/clear', json={'keys': []}).json()

    assert set(statuses(page).values()) == {'done'}
    assert cleared['notice'] == (
        f'Nothing was cleared: its outputs are the files it exported, in '
        f'exports/{batch.label}; removing the batch deletes them.'
    )


def test_clear_all_outputs_names_the_export_batches_it_left(pages: Pages) -> None:
    batch = create_export(pages.intake, label_of(pages, 'Runs'), 'files')
    reduce(opened(pages, batch.label), pages.intake.manager.client)

    cleared = pages.clear()

    assert cleared.notice == (
        'Cleared the outputs of every batch. Reduce computes them again. Left the '
        'outputs of the export batches, which are what they exported: Runs: Files '
        'export.'
    )


def test_removing_a_files_export_says_that_its_files_are_deleted(
    pages: Pages, tmp_path: Path
) -> None:
    batch = create_export(pages.intake, label_of(pages, 'Runs'), 'files')
    reduce(opened(pages, batch.label), pages.intake.manager.client)

    removed = pages.remove(batch.label, clear=False)

    assert removed.notice == (
        f'Removed Runs: Files export and the files it exported, in '
        f'exports/{batch.label}.'
    )
    assert not (exports_root(tmp_path) / batch.label).exists()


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
    assert chain_of(pages, sent.label) == ([[label]], {})
    assert chain(pages, sent.label)['shown']['chip'] == 'SciCat export'
    assert chain(pages, sent.label)['exports'] == []


def test_no_export_batch_is_a_step_of_the_chain_downstream(pages: Pages) -> None:
    label = label_of(pages, 'I(Q)')
    create_export(pages.intake, label, 'files')

    _, placed = chain_of(pages, label)

    assert placed == {label: [label_of(pages, 'Subtracted')]}


def test_two_files_exports_of_one_batch_are_numbered_and_chips_leave_out_the_read(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')
    first = opened(pages, label).post('/api/exports', json={'method': 'files'})
    second = opened(pages, label).post('/api/exports', json={'method': 'files'})

    titles = pages.intake.manager.headers()
    chips = [e['chip'] for e in chain(pages, label)['exports']]

    assert first.status_code == second.status_code == 200
    assert titles[second.json()['label']].title == 'Runs: Files export 2'
    assert chips == ['Files export', 'Files export 2']
    assert chain(pages, second.json()['label'])['shown']['chip'] == 'Files export 2'


def test_a_renamed_export_batch_shows_its_whole_title_on_its_chip(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')
    made = create_export(pages.intake, label, 'files')
    pages.intake.manager.change(made.label, title='Published set')

    (chip,) = [e['chip'] for e in chain(pages, label)['exports']]

    assert chip == 'Published set'
    assert chain(pages, made.label)['shown']['chip'] == 'Published set'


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
    assert again.json()['message'] == (
        'The batch was not made: Runs has an export batch to SciCat already: '
        'Runs: SciCat export.'
    )
    assert state(opened(pages, made.json()['label']))['export_methods'] == []


def test_an_export_batch_made_on_the_page_has_the_pi_as_owner_and_contact(
    pages: Pages,
) -> None:
    label = label_of(pages, 'Runs')

    made = opened(pages, label).post('/api/exports', json={'method': 'catalogue'})

    batch = pages.intake.manager.batch(made.json()['label'])
    assert pages.intake.manager.headers()[batch.label].title == 'Runs: SciCat export'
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


# The page of an export batch


def exported(pages: Pages, method: str) -> TestClient:
    """The page of an export batch of "Runs" by ``method``, its rows done."""
    made = pages.export(label_of(pages, 'Runs'), method)  # type: ignore[arg-type]
    page = opened(pages, made.label)
    reduce(page, pages.intake.manager.client)
    return page


def test_the_button_and_the_notices_of_an_export_batch_say_export(
    pages: Pages,
) -> None:
    made = pages.export(label_of(pages, 'Runs'), 'files')
    page = opened(pages, made.label)
    n = len(state(page)['rows'])
    before = state(page)['action']
    answer = page.post('/api/reduce', json={'which': 'remaining'}).json()
    pages.intake.manager.client.wait(pages.intake.manager.client.records())
    after = state(page)['action']

    assert (before['verb'], before['label']) == ('Export', f'Export {n} remaining')
    assert answer['notice'] == f'Exporting {n} rows.'
    assert after['label'] == 'Nothing left to export'


def test_a_reduction_batch_keeps_the_verb_reduce(pages: Pages) -> None:
    action = state(page_of(pages, 'I(Q)'))['action']

    assert action['verb'] == 'Reduce'
    assert action['label'].startswith('Reduce ')


def test_the_rows_of_an_export_batch_are_named_by_the_rows_read_once(
    pages: Pages,
) -> None:
    runs = {r['key']: r['name'] for r in state(page_of(pages, 'Runs'))['rows']}
    shown = state(exported(pages, 'files'))

    assert {r['key']: r['name'] for r in shown['rows']} == runs
    assert [c['name'] for c in shown['columns']] == ['result', 'about']


def test_a_files_export_shows_its_folder_as_a_column(pages: Pages) -> None:
    shown = state(exported(pages, 'files'))

    assert [c['name'] for c in shown['output_columns']] == ['folder']
    for row in shown['rows']:
        assert row['outputs']['folder'].endswith(row['key'])


def test_a_catalogue_export_shows_the_identity_of_each_dataset(
    pages: Pages,
) -> None:
    shown = state(exported(pages, 'catalogue'))

    assert [c['name'] for c in shown['output_columns']] == ['pid']
    assert all(row['outputs']['pid'].startswith('pid:') for row in shown['rows'])


def test_a_row_not_exported_shows_no_output(pages: Pages) -> None:
    made = pages.export(label_of(pages, 'Runs'), 'files')
    shown = state(opened(pages, made.label))

    assert all(row['outputs'] == {} for row in shown['rows'])


def test_the_result_of_a_row_of_a_files_export_lists_its_folder_and_files(
    pages: Pages,
) -> None:
    page = exported(pages, 'files')
    key = state(page)['rows'][0]['key']

    plot = page.post('/api/plot', json={'keys': [key]}).json()

    assert plot['row'] == key
    assert plot['figures'] == []
    outputs = dict(plot['outputs'])
    assert list(outputs) == ['Folder', 'Files']
    assert outputs['Folder'].endswith(key)
    assert '_record.json' in outputs['Files'].split('\n')


def test_a_spec_with_a_plain_output_has_a_column_of_it_in_the_table_file(
    pages: Pages,
) -> None:
    page = exported(pages, 'catalogue')

    text = page.get('/api/table.csv').text

    assert text.splitlines()[0].endswith(',pid')


def test_a_table_file_with_the_column_published_of_earlier_versions_loads_without_it(
    pages: Pages,
) -> None:
    page = page_of(pages, 'Runs')
    text = page.get('/api/table.csv').text.splitlines()
    text = [f'{text[0]},published', *(f'{line},pid:x' for line in text[1:])]

    loaded = page.post(
        '/api/table', params={'name': 'rows.csv'}, content='\n'.join(text)
    )

    assert loaded.status_code == 200, loaded.json()
    assert 'published' not in [n['name'] for n in loaded.json()['notes']]
