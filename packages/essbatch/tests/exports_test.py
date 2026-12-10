# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Exports as batches: a row per result, to files or to the catalogue, ADR 0017."""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from ess.batch import App, Batch, BatchManager, FolderDefinitions, Intake
from ess.batch.export import (
    create_export,
    export_settings,
    exports_root,
    is_export_spec,
)
from ess.batch.web import forms
from scitacean import model
from scitacean.testing.client import FakeClient
from scitacean.testing.transfer import FakeFileTransfer

from ess.apps import Client, Listing, Workspace
from ess.apps.fields import Fields
from ess.apps.records import Status
from ess.apps.scicat import Catalogue
from ess.apps.testing import FakeFiles, FakeStore
from ess.apps.writers import Person
from ess.spec import function_binding

from .toys import NAMED_SAMPLES, OFFSET_TEXT, SCALE, edit, scale, step_on

APP = App(
    title='Toy',
    bindings=[function_binding(SCALE, scale)],
    sources={'samples': NAMED_SAMPLES},
    writers={SCALE.name: [OFFSET_TEXT]},
    description_templates={SCALE.name: '{title}, run {key}: {name}'},
)
ADA = Person(name='Ada Lovelace', email='ada@example.org')


@pytest.fixture
def scicat() -> FakeClient:
    """A catalogue that lists the proposal of the workspace, p1."""
    scicat = FakeClient.without_login(
        url='https://scicat.example.org/api/v3', file_transfer=FakeFileTransfer()
    )
    scicat.proposals['p1'] = model.DownloadProposal(
        proposalId='p1',
        title='Micelles',
        email='office@example.org',
        ownerGroup='p1',
        pi_firstname='Ada',
        pi_lastname='Lovelace',
        pi_email='ada@example.org',
    )
    return scicat


@dataclass
class World:
    """A workspace of :data:`APP` with the batch ``scaled`` of both runs, done."""

    intake: Intake
    client: Client
    exports: Path

    @property
    def manager(self) -> BatchManager:
        return self.intake.manager

    def export(self, method: str, **options: Any) -> Batch:
        return create_export(self.intake, 'scaled', method, contact=ADA, **options)  # type: ignore[arg-type]

    def run(self, batch: Batch, keys: list[str] | None = None) -> dict[str, str]:
        """Reduce the rows of ``keys``, or all, and wait; the status of each row."""
        keys = list(batch.table().index) if keys is None else keys
        self.client.wait(list(batch.reduce(keys).values()))
        return {k: s.status for k, s in batch.state().items()}

    def output(self, batch: Batch, key: str, name: str) -> Any:
        return self.client.output(batch.state()[key].record, name)


@contextmanager
def _world(
    tmp_path: Path, catalogue: Callable[[str], Catalogue] | None
) -> Iterator[World]:
    (tmp_path / 'files').mkdir()
    files = FakeFiles('p1', tmp_path / 'files')
    files.measure(1, 1.0, role='sample', sample='water', pid='20.500/s1')
    files.measure(2, 2.0, role='sample', sample='sample A')
    exports = exports_root(tmp_path)
    workspace = Workspace(
        proposal='p1',
        files=files,
        bind=APP.bind(exports=exports, catalogue=catalogue),
        store=FakeStore(),
        workers=2,
    )
    client = Client(workspace, submitter='anna')
    manager = BatchManager(
        client,
        definitions=FolderDefinitions(tmp_path / 'definitions'),
        once=APP.once,
        exports=exports,
    )
    world = World(Intake(manager, sources=APP.row_sources), client, exports)
    scaled = world.intake.create(
        SCALE.name, title='Morning', source='samples', label='scaled'
    )
    assert set(world.run(scaled).values()) == {'done'}
    try:
        yield world
    finally:
        workspace.close()


@pytest.fixture
def world(tmp_path: Path, scicat: FakeClient) -> Iterator[World]:
    with _world(
        tmp_path, lambda _: Catalogue(client=scicat, instrument='loki')
    ) as made:
        yield made


# The specs and the rows of an export


def test_an_app_has_an_export_spec_per_method_of_each_spec_with_a_result() -> None:
    specs = APP.export_specs[SCALE.name]

    assert {m: s.name for m, s in specs.items()} == {
        'files': 'export-files-scale',
        'catalogue': 'export-catalogue-scale',
    }
    assert all(is_export_spec(s) for s in specs.values())
    assert not is_export_spec(SCALE)
    assert APP.once == {'export-catalogue-scale'}


def test_an_export_batch_has_a_row_per_row_with_a_result_keyed_alike(
    world: World,
) -> None:
    batch = world.export('files')
    table = batch.table()
    scaled = world.manager.batch('scaled').state()

    assert sorted(table.index) == ['1', '2']
    assert table['result'].to_dict() == {
        k: str(s.record.ref('offset')) for k, s in scaled.items() if s.record
    }
    assert table['row'].to_dict() == {'1': 'water', '2': 'sample A'}
    assert table['about'].to_dict() == {
        '1': 'Morning, run 1: water',
        '2': 'Morning, run 2: sample A',
    }


def test_the_first_settings_of_an_export_name_the_dataset_by_the_batch_and_row(
    world: World,
) -> None:
    assert export_settings(world.manager, 'scaled', ADA) == {
        'dataset_name': 'Morning {row}',
        'description': '',
        'owner': 'Ada Lovelace',
        'contact_email': 'ada@example.org',
    }
    batch = world.export('files')
    assert batch.settings['dataset_name'] == 'Morning {row}'
    assert world.manager.headers()[batch.label].title == 'Morning: files'


def test_the_settings_offer_the_formats_as_a_picker_and_the_outputs_as_boxes(
    world: World,
) -> None:
    spec = APP.export_specs[SCALE.name]['files']
    fields = Fields(spec.params, Listing(world.client), title=spec.title)

    nodes = {n.path[0]: n for n in forms.tree(fields)}

    assert (nodes['format'].kind, nodes['format'].input) == ('input', 'pick')
    assert nodes['format'].options == ['offset-text', 'scipp-hdf5']
    assert nodes['outputs'].kind == 'multiselect'
    assert nodes['outputs'].options == ['offset', 'total']


# Files


def test_a_files_export_writes_a_folder_per_row_under_the_exports_root(
    world: World,
) -> None:
    batch = world.export('files', export_label='files')

    assert world.run(batch) == {'1': 'done', '2': 'done'}

    folder = world.exports / 'files' / '1'
    assert world.output(batch, '1', 'folder') == str(folder)
    assert world.output(batch, '1', 'files') == ['_record.json', 'offset.txt']
    assert (folder / 'offset.txt').read_text() == (
        'Morning water: 1.0\nMorning, run 1: water'
    )


def test_a_files_export_reduced_again_replaces_its_folder(world: World) -> None:
    batch = world.export('files', export_label='files')
    world.run(batch)
    (world.exports / 'files' / '1' / 'left.txt').write_text('')
    batch.settings = {**batch.settings, 'format': 'scipp-hdf5'}

    assert world.run(batch, ['1'])['1'] == 'done'

    assert sorted(p.name for p in (world.exports / 'files' / '1').iterdir()) == [
        '_record.json',
        'offset.h5',
        'total.h5',
    ]


def test_removing_a_files_export_batch_removes_its_folders(world: World) -> None:
    batch = world.export('files', export_label='files')
    world.run(batch)

    world.manager.remove('files')

    assert not (world.exports / 'files').exists()


# The catalogue


def test_a_catalogue_export_publishes_the_result_of_each_row(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')

    assert world.run(batch) == {'1': 'done', '2': 'done'}

    pid = world.output(batch, '1', 'pid')
    dataset = scicat.get_dataset(pid.removeprefix('pid:'))
    result = world.manager.batch('scaled').state()['1'].record
    assert dataset.meta['record'] == result.id
    assert [str(p) for p in dataset.input_datasets] == ['20.500/s1']
    assert dataset.name == 'Morning water'
    assert dataset.description == 'Morning, run 1: water'
    assert dataset.owner == 'Ada Lovelace'
    assert len(scicat.datasets) == 2


def test_a_row_exported_to_the_catalogue_is_not_exported_again(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    world.run(batch)

    assert batch.state()['1'].final
    assert not batch.state()['1'].problems
    with pytest.raises(ValueError, match='runs once'):
        batch.reduce(['1'])
    assert len(scicat.datasets) == 2


def test_a_row_whose_settings_changed_is_not_exported_again(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    world.run(batch)
    batch.settings = {**batch.settings, 'description': 'Changed.'}

    states = batch.state()

    assert states['1'].status == 'settings changed'
    assert states['1'].final
    with pytest.raises(ValueError, match='its result is settings changed'):
        batch.reduce(['1'])
    assert len(scicat.datasets) == 2


@pytest.mark.parametrize(
    'clear',
    [
        lambda world, batch: batch.clear(),
        lambda world, batch: world.manager.clear(),
    ],
    ids=['batch', 'manager'],
)
def test_clearing_a_catalogue_export_keeps_what_says_it_was_exported(
    world: World, clear: Callable[[World, Batch], None]
) -> None:
    batch = world.export('catalogue')
    world.run(batch)

    clear(world, batch)

    assert {k: s.status for k, s in batch.state().items()} == {
        '1': 'done',
        '2': 'done',
    }
    assert world.output(batch, '1', 'pid').startswith('pid:')


def test_removing_a_catalogue_export_with_clear_keeps_its_outputs(
    world: World,
) -> None:
    batch = world.export('catalogue')
    world.run(batch)
    record = batch.state()['1'].record

    world.manager.remove(batch.label, clear=True)

    assert world.client.cleared([record]) == [False]
    assert world.client.output(record, 'pid').startswith('pid:')


def test_a_newer_result_is_exported_as_a_new_dataset(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    world.run(batch)
    first = world.output(batch, '1', 'pid')
    scaled = world.manager.batch('scaled')
    scaled.settings = {'factor': 2.0}
    world.run(scaled, ['1'])
    world.intake.add_rows(batch.label, ['1'], replace=True)

    assert batch.state()['1'].status == 'outdated'
    assert world.run(batch, ['1'])['1'] == 'done'

    assert world.output(batch, '1', 'pid') != first
    assert len(scicat.datasets) == 3


def test_a_row_exported_under_another_name_is_refused_naming_its_dataset(
    world: World, scicat: FakeClient
) -> None:
    batch = world.intake.create(
        'export-catalogue-scale',
        title='Named',
        source='export-scale',
        upstream={'results': 'scaled'},
        settings=export_settings(world.manager, 'scaled', ADA),
        parameter_columns=['dataset_name'],
    )
    world.run(batch)
    pid = world.output(batch, '1', 'pid')
    edit(batch, '1', dataset_name='Water {key}')

    assert batch.state()['1'].status == 'outdated'
    assert world.run(batch, ['1'])['1'] == 'failed'

    (error,) = world.client.failure([batch.state()['1'].record])
    assert f'in the catalogue already, as {pid}' in str(error)
    assert len(scicat.datasets) == 2


def test_a_failed_upload_fails_its_row_which_is_exported_again(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    scicat.disabled['create_dataset_model'] = RuntimeError('SciCat is down')

    assert world.run(batch, ['1'])['1'] == 'failed'
    assert not batch.state()['1'].final

    del scicat.disabled['create_dataset_model']
    assert world.run(batch, ['1'])['1'] == 'done'
    assert len(scicat.datasets) == 1


def test_a_second_export_batch_of_the_same_batch_does_not_export_it_again(
    world: World, scicat: FakeClient
) -> None:
    first = world.export('catalogue')
    world.run(first)
    pid = world.output(first, '1', 'pid')
    second = world.export('catalogue', export_label='again')

    assert world.run(second) == {'1': 'failed', '2': 'failed'}

    (error,) = world.client.failure([second.state()['1'].record])
    assert f'as {pid}' in str(error)
    assert len(scicat.datasets) == 2


class _Held:
    """A SciCat client whose uploads wait until :attr:`go` is set."""

    def __init__(self, client: FakeClient) -> None:
        self._client = client
        self.uploading = threading.Event()
        self.go = threading.Event()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def upload_new_dataset_now(self, dataset: Any) -> Any:
        self.uploading.set()
        assert self.go.wait(10)
        return self._client.upload_new_dataset_now(dataset)


def test_an_export_cancelled_during_its_upload_is_cancelled_and_logs_its_dataset(
    tmp_path: Path, scicat: FakeClient, caplog: pytest.LogCaptureFixture
) -> None:
    held = _Held(scicat)
    catalogue = Catalogue(client=held, instrument='loki')  # type: ignore[arg-type]
    with (
        caplog.at_level(logging.INFO, logger='ess.batch.export'),
        _world(tmp_path, lambda _: catalogue) as world,
    ):
        batch = world.export('catalogue')
        (record,) = batch.reduce(['1']).values()
        assert held.uploading.wait(10)
        batch.cancel(['1'])
        assert world.client.wait([record]) == [Status.CANCELLED]
        held.go.set()
        status = batch.state()['1'].status
        # The upload goes on; closing waits for it.

    assert status == 'cancelled'
    [pid] = scicat.datasets
    assert any(str(pid) in m for m in caplog.messages)


def test_without_a_catalogue_a_catalogue_export_fails_saying_so(
    tmp_path: Path,
) -> None:
    with _world(tmp_path, None) as world:
        batch = world.export('catalogue')

        assert world.run(batch, ['1'])['1'] == 'failed'

        (error,) = world.client.failure([batch.state()['1'].record])
    assert 'no catalogue to export to' in str(error)


def test_an_export_batch_can_be_made_through_the_intake_alone(world: World) -> None:
    batch = world.intake.create(
        'export-files-scale',
        title='By hand',
        source='export-scale',
        upstream={'results': 'scaled'},
        settings={'dataset_name': 'Run {key}'},
        label='by-hand',
    )

    assert world.run(batch) == {'1': 'done', '2': 'done'}
    assert (
        (world.exports / 'by-hand' / '2' / 'offset.txt')
        .read_text()
        .startswith('Run 2: 2.0')
    )


def test_an_export_reads_rows_whose_settings_changed_but_not_failed_rows(
    world: World,
) -> None:
    scaled = world.manager.batch('scaled')
    scaled.settings = {'factor': 2.0}

    batch = world.export('files')

    assert sorted(batch.table().index) == ['1', '2']
    assert pd.Series(batch.table()['result']).notna().all()


def test_an_export_batch_that_follows_exports_each_row_once_it_has_a_result(
    world: World, scicat: FakeClient
) -> None:
    later = world.intake.create(
        SCALE.name, title='Later', source='samples', label='later'
    )
    world.run(later, ['1'])
    batch = create_export(world.intake, 'later', 'catalogue', contact=ADA, follow=True)
    assert list(batch.table().index) == ['1']

    step_on(world.intake, batch.label)
    world.client.wait(world.client.records())
    world.run(later, ['2'])
    step_on(world.intake, batch.label)
    world.client.wait(world.client.records())
    step_on(world.intake, batch.label)

    assert {k: s.status for k, s in batch.state().items()} == {
        '1': 'done',
        '2': 'done',
    }
    assert len(scicat.datasets) == 2
