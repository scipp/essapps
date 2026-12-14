# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The commands of ``essbatch`` that look at a folder, such as rows and show."""

import json
import shutil
import subprocess
from importlib import import_module
from pathlib import Path

import pytest
from ess.batch import (
    BatchManager,
    FolderDefinitions,
    Intake,
)
from ess.batch.cli import main
from ess.batch.definition import TABLE
from ess.batch.table import read_text
from ess.batch.templates import load_template
from ess.batch.web.pages import Pages
from ess.batch.workflow_map import BatchChoice, WorkflowMap

from ess.apps import Template
from ess.apps.folder import open_folder
from ess.spec import edges

from .conftest import (
    BAD,
    app,
    edit,
    intake_on,
    later,
    with_app,
    write_rows,
)


def test_definitions_that_cannot_be_read_are_said_without_a_traceback(
    command: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / 'definitions').mkdir()
    (folder / 'definitions' / 'labels' / 'x').mkdir(parents=True)
    (folder / 'definitions' / 'labels' / 'x' / 'header.json').write_text('{}')
    (folder / 'definitions' / 'format.json').write_text('{"x": ')

    code = main([*command, 'rows', 'pairs'])

    assert code == 2
    assert 'definitions/format.json: ' in capsys.readouterr().err


def test_main_says_metadata_that_a_row_source_refuses_at_its_fields(
    command: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main([*with_app(folder, 'REFUSING_APP'), 'rows', 'refusing'])

    assert code == 2
    assert capsys.readouterr().err == (
        'run must be a valid integer, unable to parse string as an integer\n'
    )


def test_main_exports_the_files_of_a_table_that_it_reduced(
    command: list[str], cli_template: Path, folder: Path
) -> None:
    runs = write_rows(folder, ['1', str(BAD)])
    done, files = folder / 'done.csv', folder / 'exported.csv'
    reduced = ['reduce', str(cli_template), str(runs), '-l', 'x', '-o', str(done)]
    assert main([*command, *reduced]) == 3

    code = main(
        [*command, 'export', str(done), str(folder / 'reduced'), '-o', str(files)]
    )

    assert code == 0
    assert read_text(files).equals(read_text(done))
    assert (folder / 'reduced' / 'row-0' / 'total.h5').is_file()
    assert [p.name for p in (folder / 'reduced').iterdir()] == ['row-0']


def test_specs_lists_each_spec_that_the_bindings_bind(
    command: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*command, 'specs']) == 0

    assert capsys.readouterr().out.splitlines() == [
        'name,version,title,outputs',
        'cli-toy,1,Toy,total',
        'cli-find,1,Find,offset',
        'cli-pair,1,Pair,total',
        'cli-lock,1,Lock,total',
    ]


def test_sources_lists_each_row_source_with_the_parameters_that_it_fills(
    folder: Path, command: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*command, 'sources']) == 0

    assert capsys.readouterr().out.splitlines() == [
        'name,source_columns,reads,description',
        'pairs,sample,files: the files table with run role,A row per sample run.',
        'broken,sample,files: the files table,',
    ]


def test_batches_lists_each_batch_with_its_rows_reduced_and_source(
    command: list[str], cli_template: Path, folder: Path
) -> None:
    with intake_on(folder) as intake:
        later(intake, follow=True)
    runs = write_rows(folder, ['1', str(BAD)])
    assert main([*command, 'reduce', str(cli_template), str(runs), '-l', 'x']) == 3
    out = folder / 'batches.csv'

    assert main([*command, 'batches', '-o', str(out)]) == 0

    listed = read_text(out)
    assert list(listed.columns) == [
        'label',
        'title',
        'spec',
        'rows',
        'reduced',
        'row_source',
        'upstream',
        'follows',
    ]
    assert listed.drop(columns='label').to_dict('records') == [
        {
            'title': 'Later',
            'spec': 'cli-toy',
            'rows': '2',
            'reduced': '0',
            'row_source': 'pairs',
            'upstream': '',
            'follows': 'True',
        },
        {
            'title': 'x',
            'spec': 'cli-toy',
            'rows': '2',
            'reduced': '1',
            'row_source': '',
            'upstream': '',
            'follows': 'False',
        },
    ]


def test_show_writes_the_table_of_a_batch_with_results_and_reduces_nothing(
    command: list[str], reduced_once: Path
) -> None:
    with app(reduced_once) as batch:
        edit(batch, 'row-1', 'run:3')
    out = reduced_once / 'shown.csv'

    assert main([*command, 'show', '-l', 'x', '-o', str(out)]) == 0

    shown = read_text(out)
    assert list(shown['key']) == ['row-0', 'row-1']
    assert list(shown['status']) == ['done', 'outdated']
    with app(reduced_once) as batch:
        assert len(batch.client.records(label='x')) == 2


def test_print_record_prints_the_record_of_the_one_row_and_the_table_goes_to_o(
    command: list[str],
    cli_template: Path,
    folder: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = write_rows(folder, ['1'])
    assert main([*command, 'reduce', str(cli_template), str(runs), '-l', 'x']) == 0
    capsys.readouterr()
    out = folder / 'shown.csv'

    code = main([*command, 'show', '-l', 'x', '--print-record', '-o', str(out)])

    assert code == 0
    (record,) = read_text(out)['record']
    assert capsys.readouterr().out == f'{record}\n'


@pytest.mark.parametrize(
    ('samples', 'said'),
    [(['1', '2'], 'the batch has 2 rows'), ([str(BAD)], 'has status failed')],
    ids=['two-rows', 'failed'],
)
def test_print_record_prints_nothing_and_returns_3_without_one_done_row(
    command: list[str],
    cli_template: Path,
    folder: Path,
    samples: list[str],
    said: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = write_rows(folder, samples)
    main([*command, 'reduce', str(cli_template), str(runs), '-l', 'x'])
    capsys.readouterr()

    code = main([*command, 'show', '-l', 'x', '--print-record'])

    shown = capsys.readouterr()
    assert code == 3
    assert shown.out == ''
    assert said in shown.err


@pytest.mark.parametrize('subcommand', ['show', 'template'])
def test_a_label_without_a_batch_is_refused_with_a_message(
    command: list[str], subcommand: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*command, subcommand, '-l', 'nothing']) == 2
    assert 'nothing: no batch has the label' in capsys.readouterr().err


def test_json_writes_a_list_of_objects_one_per_row_with_the_key_as_a_field(
    command: list[str], reduced_once: Path
) -> None:
    out = reduced_once / 'shown.json'

    assert main([*command, '--json', 'show', '-l', 'x', '-o', str(out)]) == 0

    rows = json.loads(out.read_text())
    assert [(r['key'], r['sample'], r['status']) for r in rows] == [
        ('row-0', 'run:1', 'done'),
        ('row-1', 'run:2', 'done'),
    ]
    assert (rows[0]['failure'], rows[0]['record'] is None) == (None, False)


def test_the_template_of_a_spec_says_what_each_parameter_takes(
    toy_template: Path,
) -> None:
    lines = toy_template.read_text().splitlines()

    assert lines[lines.index('params:') :] == [
        'params:',
        '  # sample (required): a run. The row source pairs and broken gives it '
        'per row.',
        '  #sample:',
        '  # offset (default null): a group of the fields below, or an output of '
        'type Offset,',
        '  #     such as offset of cli-find, or null for none.',
        '  #   value (default 0.0): a number.',
        '  #offset: null',
    ]


def test_the_template_of_a_batch_holds_its_settings(
    command: list[str], reduced_once: Path
) -> None:
    path = reduced_once / 'now.yaml'

    assert main([*command, 'template', '-l', 'x', '-o', str(path)]) == 0

    assert load_template(path) == Template(
        import_module('cli_toys_batch_files').SPEC, params={'offset': {'value': 0.5}}
    )


def test_export_of_a_label_writes_the_outputs_of_its_rows_as_they_stand(
    command: list[str], reduced_once: Path
) -> None:
    out = reduced_once / 'out'

    assert main([*command, 'export', '-l', 'x', str(out)]) == 0

    assert [(out / k / 'total.h5').is_file() for k in ('row-0', 'row-1')] == [
        True,
        True,
    ]


def test_the_rows_that_main_makes_from_the_files_are_a_table_to_reduce(
    command: list[str], cli_template: Path, folder: Path
) -> None:
    runs = folder / 'runs.csv'
    out = folder / 'results.csv'

    assert main([*command, 'rows', 'pairs', '-o', str(runs)]) == 0
    code = main(
        [*command, 'reduce', str(cli_template), str(runs), '-l', 'x', '-o', str(out)]
    )

    result = read_text(out)
    assert code == 0
    assert list(result['key']) == ['1', '2', '3']
    assert list(result['status']) == ['done'] * 3


def test_the_template_of_a_spec_is_refused_naming_each_required_parameter(
    command: list[str], toy_template: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert load_template(toy_template) == Template(
        import_module('cli_toys_batch_files').SPEC
    )

    assert main([*command, 'reduce', str(toy_template), '-l', 'x']) == 2
    assert 'sample: a required parameter, not given' in capsys.readouterr().err


def test_the_template_of_a_spec_filled_in_reduces(
    command: list[str], toy_template: Path
) -> None:
    toy_template.write_text(toy_template.read_text().replace('#sample:', 'sample: 1'))

    assert main([*command, 'reduce', str(toy_template), '-l', 'x']) == 0


def test_a_file_in_a_group_is_written_as_the_template_says(
    command: list[str], folder: Path
) -> None:
    path = folder / 'pair.yaml'
    assert main([*command, 'template', 'cli-pair', '-o', str(path)]) == 0
    said = "  #   sample (required): a run, written {'@ref': file, file: ...}."
    filled = "  pair: {sample: {'@ref': file, file: run:1}}"

    lines = path.read_text().splitlines()
    path.write_text(path.read_text().replace('  #pair:', filled))

    assert said in lines
    assert main([*command, 'reduce', str(path), '-l', 'x']) == 0


# map, on the specs cli-find, cli-toy and cli-shift: cli-find gives the offset
# that cli-toy may read and that only a reference fills in cli-shift.


@pytest.fixture
def mapping(command: list[str], folder: Path) -> list[str]:
    return with_app(folder, 'MAP_APP')


def find(given: list[str], folder: Path, *rows: str) -> int:
    """
    Reduce the batch ``find`` of cli-find with the batch table ``rows``, else
    make it of no rows of the source pairs.
    """
    template = folder / 'find.yaml'
    template.write_text('spec: {name: cli-find, version: 1}\nblanks: [sample]\n')
    table = [str(write_rows(folder, list(rows)))] if rows else []
    later = [] if rows else ['--source', 'pairs', '--later']
    return main([*given, 'reduce', str(template), *table, *later, '-l', 'find'])


def missing(given: list[str], capsys: pytest.CaptureFixture[str]) -> list[str]:
    capsys.readouterr()
    assert main([*given, 'map']) == 0
    return [line for line in capsys.readouterr().out.splitlines() if 'missing' in line]


def test_map_writes_a_block_per_workflow_after_those_it_reads(
    mapping: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*mapping, 'map']) == 0

    assert capsys.readouterr().out == (
        'cli-find: Find\n'
        '  needs    sample\n'
        '  gives    offset\n'
        '  sources  pairs\n'
        '\n'
        'cli-toy: Toy\n'
        '  needs    sample\n'
        '           offset: offset of cli-find, or a value\n'
        '  gives    total\n'
        '  sources  pairs, found\n'
        '\n'
        'cli-shift: Shift\n'
        '  needs    sample\n'
        '           offset: offset of cli-find\n'
        '  gives    total\n'
        '  sources  pairs, found\n'
        '  missing  offset: needs a batch of cli-find\n'
    )


def test_map_says_a_need_is_missing_until_a_row_of_a_batch_that_gives_it_is_done(
    mapping: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert find(mapping, folder) == 0
    failed = missing(mapping, capsys)
    assert find(mapping, folder, '1') == 0

    assert failed == ['  missing  offset: no row of find has a result yet']
    assert missing(mapping, capsys) == []


def test_map_names_the_batch_that_the_source_of_a_batch_reads(
    mapping: list[str],
    folder: Path,
    cli_template: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert find(mapping, folder) == 0
    chain = [str(cli_template), '--source', 'found', '--upstream', 'find=find']
    assert main([*mapping, 'reduce', *chain, '-l', 'chain']) == 0
    capsys.readouterr()

    assert main([*mapping, 'map']) == 0

    toy = capsys.readouterr().out.split('\n\n')[1]
    assert toy.startswith('cli-toy: Toy\n')
    assert toy.endswith('  batches  chain\n  reads    found reads find (cli-find)')


def test_map_as_json_is_the_map_of_the_page(mapping: list[str], folder: Path) -> None:
    assert find(mapping, folder) == 0
    out = folder / 'map.json'

    assert main([*mapping, '--json', 'map', '-o', str(out)]) == 0

    module = import_module('cli_toys_batch_files')
    with open_folder(folder, module.MAP_APP.bindings) as client:
        manager = BatchManager(client, definitions=FolderDefinitions(folder))
        page = Pages(Intake(manager, sources=module.MAP_APP.sources)).map()
    assert WorkflowMap.model_validate_json(out.read_text()) == page
    assert [u.batches for n in page.nodes for u in n.unmet] == [
        [BatchChoice(label='find', title='find')]
    ]


def test_map_names_a_batch_that_cannot_be_read_on_stderr_and_leaves_it_out(
    mapping: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert find(mapping, folder) == 0
    FolderDefinitions(folder).save(TABLE.key('find'), {'nonsense': 1})
    capsys.readouterr()

    assert main([*mapping, 'map']) == 0

    shown = capsys.readouterr()
    assert 'find: ' in shown.err
    assert 'table.json: not a table' in shown.err
    assert '  missing  offset: needs a batch of cli-find\n' in shown.out


NEEDS_APP = """
from ess.batch import App
from ess.spec import Referenced, WorkflowSpec, function_binding
from pydantic import BaseModel, create_model


class Centre(BaseModel):
    x: float = 0.0


class Mask(BaseModel):
    pixels: int = 0


Settings = create_model('Settings', centre=(Referenced[Centre], ...))
Row = create_model('Row', mask=(Referenced[Mask], ...))
Params = create_model(
    'Params',
    start=(Centre | Referenced[Centre], Centre()),
    settings=(Settings, ...),
    rows=(list[Row], []),
    mask=(Referenced[Mask], ...),
    masks=(Referenced[Mask], ...),
)
Outputs = create_model(
    'Outputs', found_centre=(Centre, ...), found_mask=(list[Mask], ...)
)
REFINE = WorkflowSpec(
    name='refine', version=1, title='Refine', description='A toy.',
    params=Params, outputs=Outputs,
)
APP = App(
    title='Needs', bindings=[function_binding(REFINE, lambda params: None)],
    sources={},
)
"""


def test_map_needs_has_a_line_per_position_that_an_output_fills(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / 'cli_needs_app.py').write_text(NEEDS_APP)
    monkeypatch.syspath_prepend(folder)

    assert main(['-w', str(folder), '-a', 'cli_needs_app:APP', 'map']) == 0

    needs = capsys.readouterr().out.split('  gives')[0]
    assert needs == (
        'refine: Refine\n'
        '  needs    start: found_centre of refine, or a value\n'
        '           settings.centre: found_centre of refine\n'
        '           rows[].mask: found_mask[] of refine\n'
        '           mask: found_mask[] of refine\n'
        '           masks: found_mask[] of refine\n'
    )


@pytest.mark.skipif(shutil.which('dot') is None, reason='needs Graphviz')
def test_map_dot_is_a_graphviz_graph_with_an_edge_per_output_and_parameter(
    mapping: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    module = import_module('cli_toys_batch_files')
    specs = [binding.spec for binding in module.MAP_APP.bindings]

    assert main([*mapping, 'map', '--dot']) == 0

    text = capsys.readouterr().out
    drawn = subprocess.run(  # noqa: S603
        [str(shutil.which('dot')), '-Tsvg'],
        input=text,
        capture_output=True,
        text=True,
        check=False,
    )
    assert drawn.returncode == 0, drawn.stderr
    assert sum(' -> ' in line for line in text.splitlines()) == len(edges(specs))


def test_map_refuses_json_and_dot_together(
    mapping: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main([*mapping, '--json', 'map', '--dot'])

    assert exited.value.code == 2
    assert capsys.readouterr().err.endswith('error: give --json or --dot, not both\n')


def test_an_export_batch_made_with_the_command_writes_a_folder_per_row(
    mapping: list[str], folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert find(mapping, folder, '1') == 0
    template = folder / 'exported.yaml'
    template.write_text(
        'spec: {name: export-files-cli-find, version: 1}\nblanks: [result, name]\n'
    )
    capsys.readouterr()

    reduce = ['--source', 'export-cli-find', '--upstream', 'results=find']
    assert main([*mapping, 'reduce', str(template), *reduce, '-l', 'out']) == 0
    capsys.readouterr()

    written = folder / 'exports' / 'out' / 'row-0'
    assert sorted(p.name for p in written.iterdir()) == ['_record.json', 'offset.h5']
    assert main([*mapping, 'map']) == 0
    assert 'export' not in capsys.readouterr().out
