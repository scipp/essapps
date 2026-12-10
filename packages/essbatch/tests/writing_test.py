# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Writing the results of a batch by its export options."""

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from ess.batch import Batch, BatchManager, FolderDefinitions
from ess.batch.definition import ExportOptions
from ess.batch.writing import Writing, load_options

from ess.apps import Client
from ess.apps.writers import Person, Writer

from . import toys
from .toys import TEXT

ADA = Person(name='Ada Lovelace', email='ada@example.org')


@pytest.fixture
def writing(manager: BatchManager) -> Writing:
    return Writing(manager, {'plain': [TEXT]}, ADA)


def test_until_set_the_export_options_have_the_first_writer_each_output_and_the_contact(
    writing: Writing, done_batch: Batch
) -> None:
    assert writing.options(done_batch.label) == ExportOptions(
        format='text',
        outputs=('total',),
        description='2 mm cells',
        owner='Ada Lovelace',
        contact_email='ada@example.org',
    )
    assert [w.name for w in writing.writers(done_batch.label)] == [
        'text',
        'scipp-hdf5',
    ]


def test_without_writers_or_contact_the_export_options_are_scipp_hdf5_and_no_owner(
    manager: BatchManager, done_batch: Batch
) -> None:
    options = Writing(manager, {}).options(done_batch.label)

    assert (options.format, options.owner, options.contact_email) == (
        'scipp-hdf5',
        '',
        '',
    )


def test_export_options_set_are_kept_with_the_batch(
    writing: Writing, done_batch: Batch, client: Client, definitions: FolderDefinitions
) -> None:
    options = ExportOptions(format='scipp-hdf5', outputs=('total',), name='{key}')

    writing.set_options(done_batch.label, options)

    again = Writing(BatchManager(client, definitions=definitions), {})
    assert again.options(done_batch.label) == options


def test_export_options_are_stored_in_the_file_that_older_workspaces_hold(
    writing: Writing, done_batch: Batch, tmp_path: Path
) -> None:
    writing.set_options(done_batch.label, ExportOptions(format='text'))

    stored = [p.name for p in (tmp_path / 'workspace').rglob('*options.json')]
    assert stored == ['output_options.json']


@pytest.mark.parametrize(
    ('options', 'match'),
    [
        (
            ExportOptions(format='xye', outputs=('total',)),
            'no writer of the format xye',
        ),
        (ExportOptions(format='text', outputs=('iofq',)), 'plain has no output iofq'),
        (ExportOptions(format='scipp-hdf5'), 'scipp HDF5 writes the outputs chosen'),
    ],
)
def test_export_options_of_another_format_or_output_or_none_chosen_are_refused(
    writing: Writing, done_batch: Batch, options: ExportOptions, match: str
) -> None:
    before = writing.options(done_batch.label)

    with pytest.raises(ValueError, match=match):
        writing.set_options(done_batch.label, options)
    assert writing.options(done_batch.label) == before


@pytest.mark.parametrize(
    ('name', 'match'),
    [
        ('{title} {sample}', 'not {sample}'),
        ('{title:>99}', 'not {title:>99}'),
        ('{title!r}', 'not {title!r}'),
        ('{0}', 'not {0}'),
        ('{title.upper}', 'not {title.upper}'),
        ('{title', 'do not match'),
        (' ', 'not empty'),
    ],
)
def test_a_name_with_another_field_a_format_or_nothing_is_refused(
    name: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        ExportOptions(format='text', name=name)


def test_a_row_is_written_by_the_export_options_with_its_record(
    writing: Writing, done_batch: Batch, tmp_path: Path
) -> None:
    record = done_batch.state(['1'])['1'].record
    assert record is not None

    writing.by_options(done_batch.label)[0]('1', record, tmp_path / '1')

    assert sorted(p.name for p in (tmp_path / '1').iterdir()) == [
        '_record.json',
        'total.txt',
    ]
    assert (tmp_path / '1' / 'total.txt').read_text() == 'Morning water: 1.0'
    written = json.loads((tmp_path / '1' / '_record.json').read_text())
    assert written['id'] == record.id


def test_kept_export_options_of_a_format_this_process_lacks_are_refused(
    writing: Writing, manager: BatchManager, done_batch: Batch
) -> None:
    writing.set_options(done_batch.label, ExportOptions(format='text'))

    with pytest.raises(ValueError, match='no writer of the format text'):
        Writing(manager, {}).by_options(done_batch.label)


@pytest.mark.parametrize(
    ('templates', 'match'),
    [({'nope': 'Run {key}'}, 'nope'), ({'plain': 'Run {key:>5}'}, 'not {key:>5}')],
)
def test_description_templates_of_unknown_specs_or_with_a_format_are_refused(
    manager: BatchManager, templates: Mapping[str, str], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        Writing(manager, {}, description_templates=templates)


def test_title_is_the_title_of_the_batch_even_beside_a_column_named_title(
    manager: BatchManager, done_batch: Batch
) -> None:
    toys.edit(done_batch, '1', title='Evening')
    writing = Writing(manager, {}, description_templates={'plain': '{title}'})

    _, metadata = writing.by_options(done_batch.label)

    assert metadata['1'].description == 'Morning\n\n2 mm cells'


@pytest.mark.parametrize(
    ('writers', 'match'),
    [
        ({'plain': [replace(TEXT, outputs=('iofq',))]}, 'reads iofq'),
        ({'nope': [TEXT]}, 'nope'),
        ({'plain': [TEXT, TEXT]}, 'one format'),
    ],
)
def test_writers_of_unknown_specs_outputs_or_twice_one_format_are_refused(
    manager: BatchManager, writers: Mapping[str, list[Writer]], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        Writing(manager, writers)


def test_the_options_text_shows_the_description_template_and_is_read_back(
    manager: BatchManager, done_batch: Batch, tmp_path: Path
) -> None:
    writing = Writing(
        manager, {}, description_templates={'plain': 'Run {run}\nof {name}'}
    )
    path = tmp_path / 'options.yaml'
    path.write_text(writing.options_text(done_batch.label))

    assert '#   Run {run}\n#   of {name}\n' in path.read_text()
    assert load_options(path) == writing.options(done_batch.label)


def test_the_description_template_is_filled_per_row_and_the_options_description_follows(
    manager: BatchManager, done_batch: Batch
) -> None:
    fixed = '{title}: {name} of run {run} in {sample}, {thickness} mm, key {key}'
    writing = Writing(manager, {}, description_templates={'plain': fixed})

    _, metadata = writing.by_options(done_batch.label)

    assert {key: m.description for key, m in metadata.items()} == {
        '1': 'Morning: water of run 1 in pid:20.500/s1,  mm, key 1\n\n2 mm cells',
        '2': 'Morning: sample A of run 2 in pid:20.500/s2,  mm, key 2\n\n2 mm cells',
    }


def test_a_description_template_the_batch_has_no_column_for_is_refused(
    manager: BatchManager, done_batch: Batch
) -> None:
    writing = Writing(manager, {}, description_templates={'plain': 'Can {can}'})

    with pytest.raises(ValueError, match=r'holds \{can\}, .*: add a column can$'):
        writing.by_options(done_batch.label)


def test_removing_the_batch_forgets_its_export_options(
    writing: Writing, done_batch: Batch, manager: BatchManager
) -> None:
    writing.set_options(done_batch.label, ExportOptions(format='text'))

    manager.remove(done_batch.label)

    assert manager.definitions.labels() == []
