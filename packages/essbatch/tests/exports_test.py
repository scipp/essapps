# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Exports as batches: a row per result, to files or to the catalogue, ADR 0017."""

import dataclasses
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from ess.batch import App, Batch, BatchManager, FolderDefinitions, Intake
from ess.batch.export import (
    CatalogueExport,
    FilesExport,
    create_export,
    export_settings,
    export_source_name,
    export_spec_name,
    exports_root,
    is_export_spec,
    runs_once,
)
from ess.batch.state import left_to_reduce, ready
from ess.batch.web import forms
from ess.batch.workflow_map import workspace_map
from scitacean import ScicatCommError, model
from scitacean.testing.client import FakeClient
from scitacean.testing.transfer import FakeFileTransfer, FakeUploadConnection

from ess.apps import Client, Listing, Workspace
from ess.apps.errors import SubmitError
from ess.apps.fields import Fields
from ess.apps.folder import FolderStore
from ess.apps.log import Log
from ess.apps.protocol import RecordBinding
from ess.apps.records import Status
from ess.apps.scicat import Catalogue, principal_investigator
from ess.apps.testing import FakeFiles, FakeStore
from ess.apps.writers import SCIPP_HDF5, Person
from ess.spec import Binding, function_binding

from .toys import NAMED_SAMPLES, OFFSET_TEXT, SCALE, edit, scale, step_on

APP = App(
    title='Toy',
    bindings=[function_binding(SCALE, scale)],
    sources={'samples': NAMED_SAMPLES},
    writers={SCALE.name: [OFFSET_TEXT]},
    description_templates={SCALE.name: '{title}, run {key}: {name}'},
)
PLAIN = dataclasses.replace(APP, description_templates={})
"""The application without a description template."""
ADA = Person(name='Ada Lovelace', email='ada@example.org')


class _RefusingConnection(FakeUploadConnection):
    """As a real transfer: refuses to upload over a file, and reverts its own."""

    def upload_files(self, *files: Any) -> list[Any]:
        done = []
        try:
            for f in files:
                remote = self._remote_path(f.remote_path)
                if remote in self.files:
                    raise FileExistsError(f'File already exists at {remote}.')
                self._upload_file(remote=f.remote_path, local=f.local_path)
                done.append(f)
        except Exception:
            self.revert_upload(*done)
            raise
        return list(files)


class RefusingTransfer(FakeFileTransfer):
    """A fake file transfer that refuses an existing file, as SFTP does."""

    @contextmanager
    def connect_for_upload(  # type: ignore[override]
        self, dataset: Any, representative_file_path: Any
    ) -> Iterator[_RefusingConnection]:
        yield _RefusingConnection(
            files=self.files,
            reverted=self.reverted,
            source_folder=self.source_folder_for(dataset),
        )


@pytest.fixture
def scicat() -> FakeClient:
    """A catalogue that lists the proposal of the workspace, p1."""
    scicat = FakeClient.without_login(
        url='https://scicat.example.org/api/v3', file_transfer=RefusingTransfer()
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
    """A workspace of an application with the batch ``scaled`` of both runs."""

    intake: Intake
    client: Client
    exports: Path

    @property
    def manager(self) -> BatchManager:
        return self.intake.manager

    def export(self, method: str, **options: Any) -> Batch:
        return create_export(self.intake, 'scaled', method, contact=ADA, **options)  # type: ignore[arg-type]

    def another(self, label: str) -> Batch:
        """
        A second catalogue export batch of ``scaled``, made by the intake,
        since :func:`create_export` refuses one.
        """
        return self.intake.create(
            export_spec_name(SCALE.name, 'catalogue'),
            title='Again',
            source=export_source_name(SCALE.name),
            upstream={'results': 'scaled'},
            settings=export_settings(self.manager, 'scaled', ADA),
            label=label,
        )

    def run(self, batch: Batch, keys: list[str] | None = None) -> dict[str, str]:
        """Reduce the rows of ``keys``, or all, and wait; the status of each row."""
        keys = list(batch.table().index) if keys is None else keys
        self.client.wait(list(batch.reduce(keys).values()))
        return {k: s.status for k, s in batch.state().items()}

    def output(self, batch: Batch, key: str, name: str) -> Any:
        return self.client.output(batch.state()[key].record, name)

    def failure(self, batch: Batch, key: str) -> str:
        return str(self.client.failure([batch.state()[key].record])[0])


@contextmanager
def _world(
    tmp_path: Path,
    catalogue: Callable[[str], Catalogue] | None,
    *,
    app: App = APP,
    on_disk: bool = False,
    bind: Callable[[list[Binding[Any, Any] | RecordBinding]], list[Any]] = list,
) -> Iterator[World]:
    """
    A workspace of ``app`` in ``tmp_path``, on disk if ``on_disk``, with the
    batch ``scaled`` of both runs, done, unless it exists; the bindings are
    ``bind`` of those of ``app``.
    """
    (tmp_path / 'files').mkdir(exist_ok=True)
    files = FakeFiles('p1', tmp_path / 'files')
    files.measure(1, 1.0, role='sample', sample='water', pid='20.500/s1')
    files.measure(2, 2.0, role='sample', sample='sample A')
    exports = exports_root(tmp_path)
    stored: dict[str, Any] = {'store': FakeStore()}
    if on_disk:
        stored = {'log': Log(tmp_path / 'log.jsonl'), 'store': FolderStore(tmp_path)}
    workspace = Workspace(
        proposal='p1',
        files=files,
        bind=bind(app.bind(exports=exports, catalogue=catalogue).bindings),
        workers=2,
        **stored,
    )
    client = Client(workspace, submitter='anna')
    manager = BatchManager(
        client,
        definitions=FolderDefinitions(tmp_path / 'definitions'),
        exports=exports,
    )
    world = World(Intake(manager, sources=app.row_sources), client, exports)
    if 'scaled' not in manager.headers():
        scaled = world.intake.create(
            SCALE.name, title='Morning', source='samples', label='scaled'
        )
        assert set(world.run(scaled).values()) == {'done'}
    try:
        yield world
    finally:
        workspace.close()


def _catalogue(client: Any) -> Callable[[str], Catalogue]:
    catalogue = Catalogue(client=client, instrument='loki')
    return lambda _: catalogue


@pytest.fixture
def world(tmp_path: Path, scicat: FakeClient) -> Iterator[World]:
    with _world(tmp_path, _catalogue(scicat)) as made:
        yield made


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


class _FailsOnce:
    """A SciCat client whose first upload fails."""

    def __init__(self, client: FakeClient) -> None:
        self._client = client
        self.failed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def upload_new_dataset_now(self, dataset: Any) -> Any:
        if not self.failed:
            self.failed = True
            raise ScicatCommError('SciCat is down')
        return self._client.upload_new_dataset_now(dataset)


# The specs and the rows of an export


def test_an_app_has_an_export_spec_per_method_of_each_spec_with_a_result() -> None:
    specs = APP.export_specs[SCALE.name]

    assert {m: s.name for m, s in specs.items()} == {
        'files': 'export-files-scale',
        'catalogue': 'export-catalogue-scale',
    }
    assert all(is_export_spec(s) for s in specs.values())
    assert not is_export_spec(SCALE)
    assert [runs_once(s) for s in specs.values()] == [False, True]


def test_the_map_leaves_out_the_export_specs_and_the_export_batches(
    world: World,
) -> None:
    world.export('files', export_label='files')
    world.export('catalogue', export_label='catalogue')

    mapped = workspace_map(world.intake)

    assert [n.name for n in mapped.nodes] == [SCALE.name]
    (node,) = mapped.nodes
    assert [b.label for b in node.batches] == ['scaled']
    assert node.reads == []
    assert node.sources == ['samples']


def test_a_description_template_added_later_changes_no_export_spec() -> None:
    with_template = APP.export_specs[SCALE.name]
    without = PLAIN.export_specs[SCALE.name]

    assert {m: s.digest for m, s in with_template.items()} == {
        m: s.digest for m, s in without.items()
    }


@pytest.mark.parametrize('column', ['about', 'result'])
def test_a_description_template_may_not_name_a_column_of_the_export_batch(
    column: str,
) -> None:
    with pytest.raises(ValueError, match=f'holds {{{column}}}'):
        dataclasses.replace(APP, description_templates={SCALE.name: f'{{{column}}}'})


def test_an_application_source_may_not_have_the_name_of_an_export_source() -> None:
    with pytest.raises(ValueError, match='export-scale is the name of an export'):
        dataclasses.replace(APP, sources={'export-scale': NAMED_SAMPLES})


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
    assert table['name'].to_dict() == {'1': 'water', '2': 'sample A'}
    assert table['about'].to_dict() == {
        '1': 'Morning, run 1: water',
        '2': 'Morning, run 2: sample A',
    }


def test_an_export_batch_of_a_batch_without_a_template_column_is_refused(
    tmp_path: Path,
) -> None:
    app = dataclasses.replace(
        APP, description_templates={SCALE.name: 'at {temperature} K'}
    )
    with _world(tmp_path, None, app=app) as world:
        with pytest.raises(ValueError, match='temperature'):
            world.export('files')
        assert list(world.manager.headers()) == ['scaled']


def test_the_first_settings_of_an_export_name_the_dataset_by_the_batch_and_the_row(
    world: World,
) -> None:
    assert export_settings(world.manager, 'scaled', ADA) == {
        'dataset_name': 'Morning {name}',
        'description': '',
        'owner': 'Ada Lovelace',
        'contact_email': 'ada@example.org',
    }
    batch = world.export('files')
    to_catalogue = world.export('catalogue')
    titles = {
        label: world.manager.headers()[label].title
        for label in (batch.label, to_catalogue.label)
    }

    assert batch.settings['dataset_name'] == 'Morning {name}'
    assert sorted(titles.values()) == [
        'Morning: Files export',
        'Morning: SciCat export',
    ]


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


def test_title_in_the_about_is_the_title_of_the_batch_even_beside_a_column_title(
    world: World,
) -> None:
    scaled = world.manager.batch('scaled')
    scaled.set_table(scaled.table().assign(title=['Night', 'Night']))

    batch = world.export('files')

    assert batch.table().loc['1', 'about'] == 'Morning, run 1: water'


def test_a_files_export_without_a_template_has_no_about(tmp_path: Path) -> None:
    with _world(tmp_path, None, app=PLAIN) as world:
        batch = world.export('files', export_label='files')

        assert world.run(batch) == {'1': 'done', '2': 'done'}
    assert (tmp_path / 'exports' / 'files' / '1' / 'offset.txt').read_text() == (
        'Morning water: 1.0\n'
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


def test_a_format_whose_writer_is_gone_names_it(world: World) -> None:
    batch = world.export('files', export_label='files')
    world.run(batch, ['1'])
    record = batch.state()['1'].record
    spec = APP.export_specs[SCALE.name]['files']
    binding = FilesExport(spec, [SCIPP_HDF5], world.exports)

    with pytest.raises(ValueError, match='the format offset-text has no writer'):
        binding.compute_record(record, world.client)


@pytest.mark.parametrize(
    ('name', 'message'),
    [
        ('{format}', r'may hold \{name\} and \{key\}, not \{format\}'),
        (' ', 'not empty'),
    ],
)
def test_a_dataset_name_with_another_placeholder_or_none_is_refused(
    world: World, name: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        world.export('files', settings={'dataset_name': name})


def test_removing_a_files_export_batch_removes_its_folders_and_nothing_else(
    world: World,
) -> None:
    world.run(world.export('files', export_label='files'))
    world.run(world.export('files', export_label='other'))
    (world.exports / 'kept.txt').write_text('')

    deleted = world.manager.remove('files')

    assert deleted == world.exports / 'files'
    assert sorted(p.name for p in world.exports.iterdir()) == ['kept.txt', 'other']


def test_removing_another_batch_leaves_a_folder_of_its_label(world: World) -> None:
    world.export('catalogue', export_label='cat')
    (world.exports / 'cat').mkdir(parents=True)

    deleted = world.manager.remove('cat')

    assert deleted is None
    assert (world.exports / 'cat').is_dir()


@dataclass(frozen=True)
class _Waiting:
    """A record binding that runs ``binding`` once ``go`` is set."""

    binding: RecordBinding
    go: threading.Event

    @property
    def spec(self) -> Any:
        return self.binding.spec

    def compute_record(self, record: Any, client: Client) -> Any:
        assert self.go.wait(10)
        return self.binding.compute_record(record, client)


def test_a_files_export_batch_is_not_removed_while_an_export_of_it_runs(
    tmp_path: Path,
) -> None:
    go = threading.Event()

    def waiting(bindings: list[Any]) -> list[Any]:
        return [_Waiting(b, go) if isinstance(b, FilesExport) else b for b in bindings]

    with _world(tmp_path, None, bind=waiting) as world:
        batch = world.export('files', export_label='files')
        (record,) = batch.reduce(['1']).values()
        try:
            with pytest.raises(ValueError, match='an export of the batch has not'):
                world.manager.remove('files')
        finally:
            go.set()
        kept = 'files' in world.manager.headers()
        world.client.wait([record])
        world.manager.remove('files')

    assert kept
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
    assert dataset.type == 'derived'
    assert [str(p) for p in dataset.input_datasets] == ['20.500/s1']
    assert dataset.meta['other_inputs'] == []  # every input is in the catalogue
    assert dataset.proposal_ids == ['p1']
    assert dataset.owner_group == 'p1'
    assert dataset.meta['format'] == 'offset-text'
    assert any(s.startswith('scitacean==') for s in dataset.used_software)
    assert sorted(
        f.remote_access_path(dataset.source_folder).name for f in dataset.files
    ) == ['_record.json', 'offset.txt']
    assert dataset.name == 'Morning water'
    assert dataset.description == 'Morning, run 1: water'
    assert dataset.owner == 'Ada Lovelace'
    assert len(scicat.datasets) == 2


def test_an_input_that_the_catalogue_lacks_is_named_among_the_other_inputs(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')

    assert world.run(batch, ['2'])['2'] == 'done'

    pid = world.output(batch, '2', 'pid')
    dataset = scicat.get_dataset(pid.removeprefix('pid:'))
    assert dataset.input_datasets == []
    assert dataset.meta['other_inputs'] == ['uuid:run-2']


def test_the_principal_investigator_is_the_one_the_catalogue_names(
    scicat: FakeClient,
) -> None:
    assert principal_investigator(_catalogue(scicat)('p1'), 'p1') == ADA


@pytest.mark.parametrize('unknown', ['proposal', 'catalogue'])
def test_a_pi_the_catalogue_cannot_name_is_none(
    scicat: FakeClient, unknown: str
) -> None:
    if unknown == 'proposal':
        del scicat.proposals['p1']
    else:  # as one that cannot be reached
        scicat.disabled['get_proposal_model'] = OSError('unreachable')

    assert principal_investigator(_catalogue(scicat)('p1'), 'p1') is None


@pytest.mark.parametrize(
    ('contact', 'missing'),
    [
        (Person(name='Ada Lovelace', email=''), 'contact_email'),
        (Person(name='', email='ada@example.org'), 'owner'),
    ],
    ids=['no email', 'no name'],
)
def test_a_catalogue_export_of_a_pi_without_a_name_or_email_misses_it(
    world: World, contact: Person, missing: str
) -> None:
    batch = create_export(world.intake, 'scaled', 'catalogue', contact=contact)

    assert missing not in batch.settings
    with pytest.raises(SubmitError, match=missing):
        batch.reduce(['1'])


def test_a_row_without_a_name_names_its_dataset_by_its_key(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    edit(batch, '1', name='')

    world.run(batch)

    pid = world.output(batch, '1', 'pid')
    assert scicat.get_dataset(pid.removeprefix('pid:')).name == 'Morning 1'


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

    assert states['1'].status == 'done'
    assert states['1'].final
    assert ready(states) == []
    with pytest.raises(ValueError, match='it ran already'):
        batch.reduce(['1'])
    assert len(scicat.datasets) == 2


def test_a_row_whose_dataset_name_cell_changed_is_not_exported_again(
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

    states = batch.state()

    assert states['1'].status == 'done'
    assert states['1'].final
    assert left_to_reduce(states) == []
    with pytest.raises(ValueError, match='runs once'):
        batch.reduce(['1'])
    assert world.output(batch, '1', 'pid') == pid
    assert len(scicat.datasets) == 2


@pytest.mark.parametrize(
    'change',
    [
        lambda world: world.manager.change('scaled', title='Evening'),
        lambda world: edit(world.manager.batch('scaled'), '1', name='pure water'),
    ],
    ids=['title of the batch read', 'note of a row read'],
)
def test_a_row_replaced_from_the_batch_read_after_a_change_is_not_exported_again(
    world: World, scicat: FakeClient, change: Callable[[World], None]
) -> None:
    batch = world.export('catalogue')
    world.run(batch)
    change(world)

    changed = list(world.intake.changed_rows(batch.label).index)
    world.intake.add_rows(batch.label, changed, replace=True)

    states = batch.state()
    assert '1' in changed
    assert states['1'].final
    assert left_to_reduce(states) == []
    with pytest.raises(ValueError, match='runs once'):
        batch.reduce(changed)
    assert len(scicat.datasets) == 2


@pytest.mark.parametrize(
    ('before', 'after'), [(APP, PLAIN), (PLAIN, APP)], ids=['loses', 'gains']
)
def test_a_row_exported_stays_exported_when_the_template_changes(
    tmp_path: Path, scicat: FakeClient, before: App, after: App
) -> None:
    with _world(tmp_path, _catalogue(scicat), app=before, on_disk=True) as world:
        world.run(world.export('catalogue', export_label='cat', follow=True))

    with _world(tmp_path, _catalogue(scicat), app=after, on_disk=True) as world:
        batch = world.manager.batch('cat')
        states = batch.state()
        world.intake.add_rows('cat', ['1', '2'], replace=True)
        step = step_on(world.intake, 'cat')

        assert all(s.final and not s.spec_changed for s in states.values())
        assert all(s.final for s in batch.state().values())
        assert step.records == {}
        with pytest.raises(ValueError, match='runs once'):
            batch.reduce(['1'])
    assert len(scicat.datasets) == 2


def test_a_row_exported_stays_final_while_the_settings_are_rejected(
    world: World,
) -> None:
    exported = world.export('catalogue')
    world.run(exported)
    # As settings.json written by hand may hold them: an assignment refuses them.
    batch = Batch(
        world.client,
        exported.spec,
        label=exported.label,
        settings={**exported.settings, 'owner': ''},
        table=exported.table(),
        source_columns=exported.source_columns,
    )

    states, problems = batch.shown()

    assert problems
    assert all(s.final for s in states.values())
    assert ready(states) == []


@pytest.mark.parametrize('method', ['files', 'catalogue'])
@pytest.mark.parametrize(
    'clear',
    [
        lambda world, batch: batch.clear(),
        lambda world, batch: world.manager.clear(),
    ],
    ids=['batch', 'manager'],
)
def test_clearing_an_export_batch_leaves_what_it_exported(
    world: World, clear: Callable[[World, Batch], None], method: str
) -> None:
    batch = world.export(method, export_label='exported')
    world.run(batch)
    records = [s.record for s in batch.state().values()]

    clear(world, batch)

    assert {k: s.status for k, s in batch.state().items()} == {
        '1': 'done',
        '2': 'done',
    }
    assert world.client.cleared(records) == [False, False]
    if method == 'files':
        folders = (world.exports / 'exported').iterdir()
        assert sorted(f.name for f in folders) == ['1', '2']


def test_clearing_every_record_clears_the_batch_that_an_export_reads(
    world: World,
) -> None:
    world.run(world.export('files'))

    world.manager.clear()

    states = world.manager.batch('scaled').state()
    assert {s.status for s in states.values()} == {'cleared'}


def test_clearing_every_record_leaves_those_of_an_export_spec_no_longer_bound(
    tmp_path: Path, scicat: FakeClient
) -> None:
    with _world(tmp_path, _catalogue(scicat), on_disk=True) as world:
        batch = world.export('catalogue', export_label='cat')
        world.run(batch)
        records = [s.record for s in batch.state().values()]

    def unexported(bindings: list[Any]) -> list[Any]:
        exports = FilesExport | CatalogueExport
        return [b for b in bindings if not isinstance(b, exports)]

    with _world(tmp_path, None, on_disk=True, bind=unexported) as world:
        world.manager.clear()

        assert world.client.cleared(records) == [False, False]


def test_removing_a_catalogue_export_with_clear_keeps_its_outputs(
    world: World,
) -> None:
    batch = world.export('catalogue')
    world.run(batch)
    record = batch.state()['1'].record

    world.manager.remove(batch.label, clear=True)

    assert world.client.cleared([record]) == [False]
    assert world.client.output(record, 'pid').startswith('pid:')


def test_a_second_export_batch_to_the_catalogue_is_refused_naming_the_first(
    world: World,
) -> None:
    first = world.export('catalogue')
    title = world.manager.headers()[first.label].title

    with pytest.raises(ValueError, match='already') as refused:
        world.export('catalogue', export_label='second')

    assert str(refused.value) == (
        f'Morning has an export batch to SciCat already: {title}'
    )
    assert 'second' not in world.manager.headers()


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
    assert not batch.state()['1'].final
    assert world.run(batch, ['1'])['1'] == 'done'

    assert world.output(batch, '1', 'pid') != first
    assert len(scicat.datasets) == 3


def test_a_second_export_batch_of_the_same_batch_does_not_export_it_again(
    world: World, scicat: FakeClient
) -> None:
    first = world.export('catalogue')
    world.run(first)
    pid = world.output(first, '1', 'pid')
    second = world.another('again')

    assert world.run(second) == {'1': 'failed', '2': 'failed'}

    assert f'in the catalogue already, as {pid}' in world.failure(second, '1')
    assert len(scicat.datasets) == 2


def test_two_export_batches_running_at_once_export_a_result_once(
    tmp_path: Path, scicat: FakeClient
) -> None:
    held = _Held(scicat)
    with _world(tmp_path, _catalogue(held)) as world:
        first = world.export('catalogue')
        second = world.another('again')
        (one,) = first.reduce(['1']).values()
        assert held.uploading.wait(10)
        (two,) = second.reduce(['1']).values()
        time.sleep(0.2)  # the second record waits for the first upload
        held.go.set()
        world.client.wait([one, two])

        pid = world.output(first, '1', 'pid')
        assert second.state()['1'].status == 'failed'
        assert f'as {pid}' in world.failure(second, '1')
    assert len(scicat.datasets) == 1


def test_the_refusal_of_a_result_exported_by_another_version_names_its_dataset(
    tmp_path: Path, scicat: FakeClient
) -> None:
    with _world(tmp_path, _catalogue(scicat), on_disk=True) as world:
        first = world.export('catalogue', export_label='cat')
        world.run(first, ['1'])
        pid = world.output(first, '1', 'pid')
    spec = APP.export_specs[SCALE.name]['catalogue']
    newer = spec.model_copy(update={'version': 2})

    def bound(bindings: list[Any]) -> list[Any]:
        return [
            CatalogueExport(newer, APP.formats(SCALE.name), _catalogue(scicat))
            if b.spec.name == spec.name
            else b
            for b in bindings
        ]

    with _world(tmp_path, _catalogue(scicat), on_disk=True, bind=bound) as world:
        again = world.another('again')

        assert world.run(again, ['1']) == {'1': 'failed', '2': 'ready'}
        assert f'in the catalogue already, as {pid};' in world.failure(again, '1')


# A failed upload


def test_an_upload_that_the_catalogue_rejects_fails_its_row_which_is_exported_again(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    scicat.disabled['create_dataset_model'] = ScicatCommError('SciCat is down')

    assert world.run(batch, ['1'])['1'] == 'failed'
    assert not batch.state()['1'].final

    del scicat.disabled['create_dataset_model']
    assert world.run(batch, ['1'])['1'] == 'done'
    assert len(scicat.datasets) == 1


def test_a_failed_upload_fails_its_row_and_the_other_rows_are_exported(
    tmp_path: Path, scicat: FakeClient
) -> None:
    with _world(tmp_path, _catalogue(_FailsOnce(scicat))) as world:
        statuses = world.run(world.export('catalogue'))

    assert sorted(statuses.values()) == ['done', 'failed']
    assert len(scicat.datasets) == 1


def test_an_upload_whose_files_stayed_on_the_file_server_fails_again_saying_so(
    world: World, scicat: FakeClient
) -> None:
    batch = world.export('catalogue')
    result = batch.table().at['1', 'result'].partition('.')[0]
    scicat.disabled['create_dataset_model'] = RuntimeError('timed out')
    world.run(batch, ['1'])
    del scicat.disabled['create_dataset_model']

    assert world.run(batch, ['1'])['1'] == 'failed'

    assert world.failure(batch, '1').endswith(
        f'files of the result {result} are on the file server already, from an '
        'upload whose record did not complete: look for the record '
        f'{result} in the catalogue'
    )
    assert scicat.datasets == {}


def test_an_export_cancelled_during_its_upload_warns_of_its_dataset(
    tmp_path: Path, scicat: FakeClient, caplog: pytest.LogCaptureFixture
) -> None:
    held = _Held(scicat)
    with _world(tmp_path, _catalogue(held)) as world:
        batch = world.export('catalogue')
        (record,) = batch.reduce(['1']).values()
        assert held.uploading.wait(10)
        batch.cancel(['1'])
        assert world.client.wait([record]) == [Status.CANCELLED]
        held.go.set()
        while not scicat.datasets:
            time.sleep(0.01)  # the upload goes on
        time.sleep(0.1)
        status = batch.state()['1'].status
        again = world.run(batch, ['1'])['1']
        refusal = world.failure(batch, '1')

    [pid] = scicat.datasets
    assert status == 'cancelled'
    assert again == 'failed'
    assert f'as pid:{pid};' in refusal
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.name == 'ess.batch.export'
    assert f'cancelled during its upload: the dataset pid:{pid}' in warning.message


def test_an_export_cancelled_during_its_upload_fails_again_after_a_restart(
    tmp_path: Path, scicat: FakeClient
) -> None:
    held = _Held(scicat)
    with _world(tmp_path, _catalogue(held), on_disk=True) as world:
        batch = world.export('catalogue', export_label='cat')
        result = batch.table().at['1', 'result'].partition('.')[0]
        (record,) = batch.reduce(['1']).values()
        assert held.uploading.wait(10)
        batch.cancel(['1'])
        world.client.wait([record])
        held.go.set()

    with _world(tmp_path, _catalogue(scicat), on_disk=True) as world:
        batch = world.manager.batch('cat')

        assert world.run(batch, ['1'])['1'] == 'failed'
        assert f'look for the record {result} in the catalogue' in world.failure(
            batch, '1'
        )
    assert len(scicat.datasets) == 1


def test_without_a_catalogue_a_catalogue_export_fails_saying_so(
    tmp_path: Path,
) -> None:
    with _world(tmp_path, None) as world:
        batch = world.export('catalogue')

        assert world.run(batch, ['1'])['1'] == 'failed'

        assert 'no catalogue to export to' in world.failure(batch, '1')


# Batches of exports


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
