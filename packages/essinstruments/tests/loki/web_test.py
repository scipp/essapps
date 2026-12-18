# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The LoKI batch page on a workspace folder."""

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from ess.batch import (
    Bound,
    FileSources,
    FolderDefinitions,
    Header,
    WorkspaceHeader,
    create_workspace,
    file_sources,
    open_workspace,
)
from ess.batch.export import exports_root
from ess.batch.web import Launcher, Pages, create_app, create_launch_app, pages_of
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.specs import IOFQ, SUBTRACT
from fastapi.testclient import TestClient

from ess.apps import Client
from ess.apps.files import FolderFiles
from ess.apps.folder import write_files_table

LOCAL = WorkspaceHeader(Header('LoKI'))


def opened(folder: Path) -> tuple[Client, FolderDefinitions, Bound]:
    """The local workspace in ``folder``, opened with LoKI bound to it."""
    bound = LOKI.bind(exports=exports_root(folder))
    client, definitions = open_workspace(
        folder, LOCAL, bound.bindings, allowed=file_sources(['local'])
    )
    return client, definitions, bound


def build(
    client: Client,
    definitions: FolderDefinitions,
    bound: Bound,
    *,
    follow: bool = False,
) -> Pages:
    """
    The pages of :data:`LOKI` on a local workspace; with ``follow``, every
    first batch follows.
    """
    first = [
        dataclasses.replace(b, follow=b.follow or follow) for b in LOKI.first['local']
    ]
    app = dataclasses.replace(LOKI, first={'local': first})
    return pages_of(app, client, definitions, LOCAL, bound)


def register(
    folder: Path, *runs: tuple[int, str, str], cans: Mapping[int, int] | None = None
) -> None:
    """
    List ``runs``, each a run, its role and its sample, in ``files.csv``, each
    with an empty file, and the can of each sample run in ``cans``.
    """
    (folder / 'raw').mkdir(exist_ok=True)
    for r, _, _ in runs:
        (folder / 'raw' / f'{r}.nxs').touch()
    write_files_table(
        folder,
        [
            {'file': f'raw/{r}.nxs', 'run': r, 'kind': 'raw', 'role': role}
            | {'sample': sample, 'can': (cans or {}).get(r)}
            for r, role, sample in runs
        ],
    )


def page_of(pages: Pages, title: str) -> TestClient:
    """The page of the batch ``title``."""
    (label,) = [b.label for b in pages.batches().rows if b.title == title]
    return TestClient(create_app(pages), base_url=f'http://testserver/batches/{label}/')


def test_the_role_of_a_run_is_chosen_among_the_roles_on_the_page_of_the_runs(
    tmp_path: Path,
) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        notes = (
            page_of(build(client, definitions, bound), 'Runs')
            .get('/api/state')
            .json()['notes']
        )

    (role,) = [note for note in notes if note['name'] == 'role']
    assert role['editor'] == {
        'type': 'select',
        'options': ['sample', 'transmission', 'background', 'empty_beam'],
    }
    assert [note['title'] for note in notes] == [
        'Role',
        'Sample name',
        'Can run',
        'Sequence',
        'Verdict',
    ]


def test_the_verdict_on_a_run_is_chosen_on_the_page_of_the_runs_and_empty_at_first(
    tmp_path: Path,
) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        state = page_of(build(client, definitions, bound), 'Runs').get('/api/state')
    shown = state.json()

    (verdict,) = [note for note in shown['notes'] if note['name'] == 'verdict']
    assert verdict['editor'] == {
        'type': 'select',
        'options': ['good', 'undecided', 'bad'],
    }
    assert [row['cells']['verdict']['text'] for row in shown['rows']] == ['']


def test_a_verdict_set_on_the_page_of_iofq_changes_the_rows_that_combined_offers(
    tmp_path: Path,
) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'), (2, 'transmission', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        pages = build(client, definitions, bound)
        iofq = page_of(pages, 'I(Q)').get('/api/state').json()
        (column,) = iofq['shown']
        (row,) = iofq['rows']
        runs = {'runs': column['home']}
        before = pages.intake.rows_of('combined', runs)
        edit = {
            'keys': [row['shown']['verdict']['home']],
            'column': column['home_column'],
            'value': 'good',
        }
        home = TestClient(
            create_app(pages), base_url=f'http://testserver/batches/{column["home"]}/'
        )
        assert home.post('/api/cells', json=edit).status_code == 200
        after = pages.intake.rows_of('combined', runs)

    assert (column['title'], column['home_title']) == ('Verdict', 'Runs')
    assert list(before.index) == []
    assert list(after.index) == ['1']


def test_a_local_workspace_opens_with_the_runs_a_batch_of_iofq_and_one_subtracted(
    tmp_path: Path,
) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(
        folder,
        (1, 'background', 'can'),
        (2, 'transmission', 'can'),
        (3, 'sample', 'a'),
        (4, 'transmission', 'a'),
        cans={3: 1},
    )
    client, definitions, bound = opened(folder)
    with client:
        pages = build(client, definitions, bound)
        runs = page_of(pages, 'Runs').get('/api/state').json()
        iofq = page_of(pages, 'I(Q)').get('/api/state').json()
        subtracted = page_of(pages, 'Subtracted').get('/api/state').json()
        intake = pages.intake
        titles = {label: h.title for label, h in intake.manager.headers().items()}
        made = {
            title: (
                intake.manager.batch(label).spec.name,
                {name: titles[read] for name, read in intake.upstream(label).items()},
            )
            for label, title in titles.items()
        }

    assert [r['key'] for r in runs['rows']] == ['1', '2', '3', '4']
    assert [r['key'] for r in iofq['rows']] == ['1', '3']
    assert subtracted['rows'] == []  # until the I(Q) of 1 and 3 is done
    assert made == {
        'Runs': ('loki-run-summary', {}),
        'I(Q)': ('loki-iofq', {'runs': 'Runs'}),
        'Subtracted': ('loki-subtract', {'runs': 'Runs', 'iofq': 'I(Q)'}),
    }


def test_the_header_summarizes_each_batch_by_its_run_range(tmp_path: Path) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(
        folder,
        (1, 'background', 'can'),
        (2, 'transmission', 'can'),
        (3, 'sample', 'a'),
        (4, 'transmission', 'a'),
    )
    client, definitions, bound = opened(folder)
    with client:
        pages = build(client, definitions, bound)
        titles = {b.label: b.title for b in pages.batches().rows}
        summaries = pages.counts().summaries

    assert {titles[label]: s for label, s in summaries.items()} == {
        'Runs': 'runs 1\N{EN DASH}4',
        'I(Q)': 'runs 1\N{EN DASH}3',
        'Subtracted': 'no runs',
    }


def test_combined_iofq_and_its_subtraction_stay_in_the_columns_of_their_specs(
    tmp_path: Path,
) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        pages = build(client, definitions, bound)
        labels = {b.title: b.label for b in pages.batches().rows}
        runs = labels['Runs']

        def columns() -> dict[str, int]:
            return pages.network(pages.batches().rows).columns

        before = columns()
        combined = pages.intake.create(
            IOFQ.name,
            title='Combined I(Q)',
            source='combined',
            upstream={'runs': runs},
        ).label
        pages.intake.create(
            SUBTRACT.name,
            title='Subtracted 2',
            source='subtracted',
            upstream={'runs': runs, 'iofq': combined},
        )
        after = columns()
        placed = {b.label: b.placed_under for b in pages.batches().rows}

    assert after == before
    assert before[IOFQ.name] < before[SUBTRACT.name]
    assert placed[combined] == runs


def test_the_runs_follow_and_the_other_batches_only_if_asked(tmp_path: Path) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'), (2, 'transmission', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        intake = build(client, definitions, bound).intake
        assert [intake.row_source(label) for label in intake.following] == ['runs']
        for label in intake.manager.headers():
            intake.manager.remove(label)
        intake = build(client, definitions, bound, follow=True).intake
        assert [intake.row_source(label) for label in intake.following] == [
            'runs',
            'measured-runs',
            'subtracted',
        ]


def test_a_run_registered_while_the_page_runs_is_added_by_a_step_of_follow(
    tmp_path: Path,
) -> None:
    def names(state: dict[str, Any]) -> list[str]:
        return [row['name'] for row in state['rows']]

    first = [(1, 'sample', 'a'), (2, 'transmission', 'a')]
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, *first)
    client, definitions, bound = opened(folder)
    with client:
        pages = build(client, definitions, bound, follow=True)
        http = page_of(pages, 'I(Q)')
        before = names(http.get('/api/state').json())
        register(folder, *first, (3, 'sample', 'b'), (4, 'transmission', 'b'))
        relisted = names(http.post('/api/relist').json())
        pages.tick()
        stepped = names(http.get('/api/state').json())

    assert (before, relisted, stepped) == (['a'], ['a'], ['a', 'b'])


@pytest.mark.parametrize('title', ['I(Q)', 'Subtracted'])
def test_downloads_and_exports_offer_nxcansas_first(tmp_path: Path, title: str) -> None:
    folder = create_workspace(tmp_path, 'loki', LOCAL)
    register(folder, (1, 'sample', 'a'), (2, 'transmission', 'a'))
    client, definitions, bound = opened(folder)
    with client:
        http = page_of(build(client, definitions, bound), title)
        shown = http.get('/api/state').json()
    spec = shown['header']['spec']
    exports = LOKI.export_specs[spec].values()

    assert [d['name'] for d in shown['downloads']] == ['nxcansas', 'scipp-hdf5']
    assert {s.params.model_fields['format'].default for s in exports} == {'nxcansas'}


def test_a_workspace_opens_with_the_first_batch_of_its_file_source(
    tmp_path: Path,
) -> None:
    local = create_workspace(tmp_path, 'local', LOCAL)
    register(local, (1, 'sample', 'a'), (2, 'transmission', 'a'))
    catalogued = WorkspaceHeader(Header('Catalogued'), 'p1', 'scicat:fake')
    create_workspace(tmp_path, 'catalogued', catalogued)
    allowed: FileSources = {
        **file_sources(['local']),
        'scicat:fake': lambda folder, proposal: FolderFiles(folder, []),
    }

    launcher = Launcher(tmp_path, LOKI, allowed=allowed)
    with TestClient(create_launch_app(launcher)) as http:
        titles = {
            name: [
                b['title']
                for b in http.get(f'/workspaces/{name}/api/batches').json()['rows']
            ]
            for name in ('local', 'catalogued')
        }

    assert titles == {
        'local': ['Runs', 'I(Q)', 'Subtracted'],
        'catalogued': ['Runs'],
    }
