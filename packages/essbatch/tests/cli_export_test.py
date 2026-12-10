# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The commands of ``essbatch`` that take results away: export of a table or a
batch, and export-batch, which makes an export batch and exports its rows, to
files or to a fake SciCat.
"""

import sys
from importlib import import_module
from pathlib import Path

import pytest
from ess.batch.cli import main
from ess.batch.table import read_text
from scitacean.testing.client import FakeClient

from .cli_look_test import find
from .conftest import with_app

CATALOGUE = '''
from scitacean import model
from scitacean.testing.client import FakeClient
from scitacean.testing.transfer import FakeFileTransfer

from ess.apps.scicat import Catalogue

SCICAT = FakeClient.without_login(
    url='https://scicat.example.org/api/v3', file_transfer=FakeFileTransfer()
)


def catalogue(proposal):
    SCICAT.proposals[proposal] = model.DownloadProposal(
        proposalId=proposal, title='Micelles', email='office@example.org',
        ownerGroup=proposal, pi_firstname='Ada', pi_lastname='Lovelace',
        pi_email='ada@example.org',
    )
    return Catalogue(client=SCICAT, instrument='toy')


def unreachable(proposal):
    raise ConnectionError('no catalogue')

'''


@pytest.fixture
def scicat(folder: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    """The fake behind ``-c cli_toys_catalogue:catalogue``, new for each test."""
    (folder / 'cli_toys_catalogue.py').write_text(CATALOGUE)
    monkeypatch.syspath_prepend(folder)
    monkeypatch.delitem(sys.modules, 'cli_toys_catalogue', raising=False)
    return import_module('cli_toys_catalogue').SCICAT


CATALOGUED = ['-c', 'cli_toys_catalogue:catalogue']


# export


def test_export_of_a_label_writes_by_the_first_writer_of_the_app(
    command: list[str], reduced_once: Path
) -> None:
    out = reduced_once / 'out'
    writing = with_app(reduced_once, 'WRITING')

    assert main([*writing, 'export', '-l', 'x', str(out)]) == 0

    assert sorted(p.name for p in (out / 'row-0').iterdir()) == [
        '_record.json',
        'total.txt',
    ]
    assert (out / 'row-0' / 'total.txt').read_text().startswith('row-0: ')


def test_export_of_a_label_in_another_format_leaves_only_its_files(
    command: list[str], reduced_once: Path
) -> None:
    out = reduced_once / 'out'
    writing = with_app(reduced_once, 'WRITING')
    assert main([*writing, 'export', '-l', 'x', str(out)]) == 0

    hdf5 = ['--format', 'scipp-hdf5']
    assert main([*writing, 'export', '-l', 'x', *hdf5, str(out)]) == 0

    assert sorted(p.name for p in (out / 'row-0').iterdir()) == [
        '_record.json',
        'total.h5',
    ]


def test_export_of_a_label_in_a_format_the_app_lacks_is_refused_naming_those_it_has(
    command: list[str], reduced_once: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = reduced_once / 'out'

    code = main([*command, 'export', '-l', 'x', '--format', 'text', str(out)])

    assert code == 2
    assert 'is written as scipp-hdf5' in capsys.readouterr().err
    assert not out.exists()


def test_export_of_a_label_does_not_contact_the_catalogue(
    command: list[str], reduced_once: Path, scicat: FakeClient
) -> None:
    unreachable = ['-c', 'cli_toys_catalogue:unreachable']
    out = reduced_once / 'out'

    assert main([*command, *unreachable, 'export', '-l', 'x', str(out)]) == 0

    assert (out / 'row-0' / 'total.h5').is_file()


# export-batch


@pytest.fixture
def found(command: list[str], folder: Path) -> list[str]:
    """The command on the batch find of cli-find, rows row-0 and row-1 done."""
    given = with_app(folder, 'MAP_APP')
    assert find(given, folder, '1', '2') == 0
    return given


def test_export_batch_to_files_makes_the_batch_and_writes_a_folder_per_row(
    found: list[str], folder: Path
) -> None:
    out = folder / 'exported.csv'

    code = main([*found, 'export-batch', '-l', 'find', '--to', 'files', '-o', str(out)])

    written = read_text(out)
    exports = folder / 'exports' / 'find-files'
    assert code == 0
    assert list(written['status']) == ['done', 'done']
    assert list(written['folder']) == [str(exports / k) for k in ('row-0', 'row-1')]
    assert (exports / 'row-0' / '_record.json').is_file()


def test_clear_on_an_export_batch_to_files_clears_nothing_and_says_why(
    found: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*found, 'export-batch', '-l', 'find', '--to', 'files']) == 0
    capsys.readouterr()

    code = main([*found, 'clear', '-l', 'find-files'])

    assert code == 0
    assert capsys.readouterr().err == (
        'cleared nothing in find-files: its outputs are the files it exported, in '
        'exports/find-files; removing the batch deletes them\n'
    )
    assert (folder / 'exports' / 'find-files' / 'row-0').is_dir()


def test_removing_an_export_batch_to_files_deletes_its_folder_and_says_so(
    found: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*found, 'export-batch', '-l', 'find', '--to', 'files']) == 0
    capsys.readouterr()

    code = main([*found, 'remove', '-l', 'find-files'])

    assert code == 0
    assert capsys.readouterr().err.startswith(
        'removed find-files and the files it exported, in exports/find-files; '
    )
    assert not (folder / 'exports' / 'find-files').exists()


def test_export_batch_to_the_catalogue_publishes_a_dataset_per_row_once(
    found: list[str], folder: Path, scicat: FakeClient
) -> None:
    out = folder / 'exported.csv'
    export = ['export-batch', '-l', 'find', '--to', 'catalogue', '--as', 'up']

    first = main([*found, *CATALOGUED, *export, '-o', str(out)])
    again = main([*found, *CATALOGUED, 'reduce', '-l', 'up'])

    written = read_text(out)
    pids = {f'pid:{pid}' for pid in scicat.datasets}
    assert (first, again) == (0, 0)
    assert set(written['pid']) == pids
    assert len(pids) == 2
    dataset = scicat.get_dataset(next(iter(scicat.datasets)))
    assert (dataset.owner, dataset.contact_email) == ('Ada Lovelace', 'ada@example.org')


def test_export_batch_takes_settings_of_set(
    found: list[str], scicat: FakeClient
) -> None:
    named = ['--set', 'dataset_name=Run {key}', '--set', 'owner=Anna']
    export = ['export-batch', '-l', 'find', '--to', 'catalogue', *named]

    assert main([*found, *CATALOGUED, *export]) == 0

    names = sorted(scicat.get_dataset(p).name for p in scicat.datasets)
    owners = {scicat.get_dataset(p).owner for p in scicat.datasets}
    assert (names, owners) == (['Run row-0', 'Run row-1'], {'Anna'})


def test_export_batch_takes_a_value_of_set_that_starts_with_a_brace_as_text(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    named = ['--set', 'dataset_name={name} again']

    code = main([*found, 'export-batch', '-l', 'find', '--to', 'files', *named])

    assert code == 0
    assert main([*found, 'template', '-l', 'find-files']) == 0
    assert "dataset_name: '{name} again'" in capsys.readouterr().out


def test_export_batch_names_the_setting_of_set_that_is_refused(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    export = ['export-batch', '-l', 'find', '--to', 'files', '--set', 'format=pdf']

    code = main([*found, *export])

    assert code == 2
    assert capsys.readouterr().err.startswith('--set format: ')


@pytest.mark.parametrize('as_label', [[], ['--as', 'find-files']])
def test_export_batch_again_says_how_to_export_the_rows_left_or_make_another(
    found: list[str], capsys: pytest.CaptureFixture[str], as_label: list[str]
) -> None:
    export = ['export-batch', '-l', 'find', '--to', 'files']
    assert main([*found, *export]) == 0
    capsys.readouterr()

    code = main([*found, *export, *as_label])

    assert code == 2
    assert capsys.readouterr().err == (
        'find-files: the export batch exists; reduce -l find-files '
        'exports its rows left, --as LABEL makes another\n'
    )


def test_export_batch_as_the_label_of_another_batch_is_refused(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    export = ['export-batch', '-l', 'find', '--to', 'files', '--as', 'find']

    code = main([*found, *export])

    assert code == 2
    assert capsys.readouterr().err == (
        'find: another batch has the label; --as LABEL gives another\n'
    )


def test_a_second_export_batch_to_the_catalogue_is_refused_naming_the_first(
    found: list[str], capsys: pytest.CaptureFixture[str], scicat: FakeClient
) -> None:
    export = ['export-batch', '-l', 'find', '--to', 'catalogue']
    assert main([*found, *CATALOGUED, *export]) == 0
    capsys.readouterr()

    code = main([*found, *CATALOGUED, *export, '--as', 'second'])

    assert code == 2
    assert capsys.readouterr().err == (
        'find has an export batch to SciCat already: find: SciCat export\n'
    )
    assert len(scicat.datasets) == 2


def test_export_batch_to_the_catalogue_without_one_is_refused(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main([*found, 'export-batch', '-l', 'find', '--to', 'catalogue'])

    assert exited.value.code == 2
    assert 'export-batch --to catalogue needs -c/--catalogue' in capsys.readouterr().err


def test_export_batch_with_a_setting_that_is_no_parameter_makes_no_batch(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    export = ['export-batch', '-l', 'find', '--to', 'files', '--set', 'nope=1']

    code = main([*found, *export])
    capsys.readouterr()
    main([*found, 'batches'])

    assert code == 2
    assert 'find-files' not in capsys.readouterr().out


def test_export_batch_of_a_batch_whose_results_cannot_be_exported_is_refused(
    command: list[str], reduced_once: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main([*command, 'export-batch', '-l', 'x', '--to', 'files'])

    assert code == 2
    assert capsys.readouterr().err == (
        'x: cli-toy has no output of a group type of its own, which an export takes\n'
    )


def test_export_batch_of_an_export_batch_says_to_export_the_batch_it_reads(
    found: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*found, 'export-batch', '-l', 'find', '--to', 'files']) == 0
    capsys.readouterr()

    code = main([*found, 'export-batch', '-l', 'find-files', '--to', 'files'])

    assert code == 2
    assert capsys.readouterr().err == (
        'find-files: an export batch; export the batch it reads\n'
    )
