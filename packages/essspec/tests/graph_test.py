# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
An output may fill a parameter of another spec, or of its own, where it fits
a ``Referenced[T]`` field at any depth.

The toy specs are made by ``_spec``, from fields as ``create_model`` takes
them. ``Centre`` and ``Mask`` are groups that an output may be.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, create_model

from ess.spec import Referenced, WorkflowSpec, dot, edges, outputs_fitting
from ess.spec.graph import Edge, Fit, field_references, references
from ess.spec.testing import check_edges, write_edges


class Centre(BaseModel):
    x: float = 0.0


class FoundCentre(Centre):
    tolerance: float = 0.1


class Mask(BaseModel):
    pixels: list[int] = []


class Given(BaseModel):
    kind: Literal['given'] = 'given'


class Find(BaseModel):
    kind: Literal['find'] = 'find'
    mask: Referenced[Mask]


def _spec(
    name: str,
    params: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
    version: int = 1,
) -> WorkflowSpec[Any, Any]:
    return WorkflowSpec(
        name=name,
        version=version,
        title=name.title(),
        description='A toy.',
        params=create_model(f'{name}Params', **(params or {})),
        outputs=create_model(f'{name}Outputs', **(outputs or {'n': (int, ...)})),
    )


CENTRE = _spec('centre', outputs={'centre': (Centre, ...)})


def _edges(*specs: WorkflowSpec[Any, Any]) -> list[str]:
    return [str(e) for e in edges(specs)]


def test_an_output_fills_a_referenced_parameter_of_its_type() -> None:
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert edges([CENTRE, iofq]) == [
        Edge('centre/v1', 'centre', 'iofq/v1', 'centre', element=False)
    ]


def test_an_output_fills_the_referenced_member_of_a_union() -> None:
    iofq = _spec('iofq', {'centre': (Centre | Referenced[Centre], Centre())})
    assert _edges(CENTRE, iofq) == ['centre/v1:centre -> iofq/v1:centre']


def test_an_output_fills_an_optional_referenced_parameter() -> None:
    iofq = _spec('iofq', {'centre': (Referenced[Centre] | None, None)})
    assert _edges(CENTRE, iofq) == ['centre/v1:centre -> iofq/v1:centre']


def test_an_output_fills_a_field_of_a_group_at_its_dotted_position() -> None:
    settings = create_model('Settings', centre=(Referenced[Centre], ...))
    iofq = _spec('iofq', {'settings': (settings, ...)})
    assert _edges(CENTRE, iofq) == ['centre/v1:centre -> iofq/v1:settings.centre']


def test_an_output_fills_each_element_of_a_list_of_references() -> None:
    row = create_model('Row', centre=(Referenced[Centre], ...))
    iofq = _spec(
        'iofq', {'centres': (list[Referenced[Centre]], []), 'rows': (list[row], [])}
    )
    assert _edges(CENTRE, iofq) == [
        'centre/v1:centre -> iofq/v1:centres[]',
        'centre/v1:centre -> iofq/v1:rows[].centre',
    ]


def test_an_output_fills_a_field_of_an_alternative_at_the_position_of_its_tag() -> None:
    masking = _spec('masking', outputs={'mask': (Mask, ...)})
    iofq = _spec(
        'iofq',
        {'centre': (Annotated[Given | Find, Field(discriminator='kind')], Given())},
    )
    assert _edges(masking, iofq) == ['masking/v1:mask -> iofq/v1:centre.find.mask']


def test_an_element_of_a_list_or_dict_output_fills_a_parameter_marked_in_text() -> None:
    scan = _spec(
        'scan',
        outputs={'centres': (list[Centre], ...), 'by_bank': (dict[str, Centre], ...)},
    )
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert all(e.element for e in edges([scan, iofq]))
    assert _edges(scan, iofq) == [
        'scan/v1:by_bank[] -> iofq/v1:centre',
        'scan/v1:centres[] -> iofq/v1:centre',
    ]


def test_the_outputs_fitting_a_type_are_whole_outputs_and_elements_in_order() -> None:
    scan = _spec(
        'scan',
        outputs={
            'centres': (list[Centre], ...),
            'centre': (FoundCentre | None, None),
            'mask': (Mask, ...),
        },
    )
    assert outputs_fitting(scan, Centre) == [
        Fit('centres', element=True),
        Fit('centre', element=False),
    ]


def test_two_specs_may_produce_the_output_that_fills_one_parameter() -> None:
    other = _spec('other', outputs={'found': (Centre, ...)})
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert _edges(CENTRE, other, iofq) == [
        'centre/v1:centre -> iofq/v1:centre',
        'other/v1:found -> iofq/v1:centre',
    ]


def test_an_output_may_fill_a_parameter_of_its_own_spec() -> None:
    refine = _spec(
        'refine',
        {'start': (Centre | Referenced[Centre], Centre())},
        {'centre': (Centre, ...)},
    )
    assert _edges(refine) == ['refine/v1:centre -> refine/v1:start']


def test_no_edge_joins_an_output_to_a_field_of_another_type() -> None:
    iofq = _spec(
        'iofq', {'mask': (Referenced[Mask], ...), 'centre': (Centre, Centre())}
    )
    assert _edges(CENTRE, iofq) == []


def test_an_output_of_a_subclass_fills_a_parameter_of_its_base() -> None:
    finder = _spec('finder', outputs={'centre': (FoundCentre, ...)})
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert _edges(finder, iofq) == ['finder/v1:centre -> iofq/v1:centre']


def test_two_versions_of_a_spec_are_two_nodes() -> None:
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    newer = _spec('centre', outputs={'centre': (Centre, ...)}, version=2)
    assert _edges(CENTRE, newer, iofq) == [
        'centre/v1:centre -> iofq/v1:centre',
        'centre/v2:centre -> iofq/v1:centre',
    ]


def test_the_fields_that_accept_a_reference_are_given_with_their_shape() -> None:
    row = create_model('Row', mask=(Referenced[Mask], ...))
    params = create_model(
        'Params',
        centre=(Centre | Referenced[Centre] | None, None),
        rows=(list[row], []),
        bins=(int, 10),
    )
    found = references(params)
    assert list(found) == ['centre', 'rows[].mask']
    assert (found['centre'].none, found['centre'].inline is not None) == (True, True)
    assert (found['rows[].mask'].none, found['rows[].mask'].inline) == (False, None)


def test_the_positions_in_one_field_are_those_of_the_params_under_its_name() -> None:
    params = create_model(
        'Params',
        centre=(Annotated[Given | Find, Field(discriminator='kind')], Given()),
        mask=(Referenced[Mask], ...),
        bins=(int, 10),
    )
    fields = params.model_fields

    found = {name: field_references(name, info) for name, info in fields.items()}

    assert {name: list(at) for name, at in found.items()} == {
        'centre': ['centre.find.mask'],
        'mask': ['mask'],
        'bins': [],
    }
    assert found['centre'] | found['mask'] == references(params)


def test_two_specs_of_one_name_and_version_are_rejected() -> None:
    with pytest.raises(ValueError, match='centre/v1: two specs'):
        edges([CENTRE, CENTRE])


@pytest.fixture
def specs() -> list[WorkflowSpec[Any, Any]]:
    return [CENTRE, _spec('iofq', {'centre': (Referenced[Centre], ...)})]


def test_check_edges_passes_for_the_file_write_edges_wrote(
    specs: list[WorkflowSpec[Any, Any]], tmp_path: Path
) -> None:
    path = tmp_path / 'edges.txt'
    write_edges(specs, path)
    check_edges(specs, path)


def test_check_edges_shows_each_edge_added_and_removed(
    specs: list[WorkflowSpec[Any, Any]], tmp_path: Path
) -> None:
    path = tmp_path / 'edges.txt'
    write_edges(specs, path)
    specs[1] = _spec('iofq', {'start': (Referenced[Centre], ...)})
    with pytest.raises(AssertionError) as error:
        check_edges(specs, path)
    assert str(error.value).splitlines()[1:] == [
        '+ centre/v1:centre -> iofq/v1:start',
        '- centre/v1:centre -> iofq/v1:centre',
    ]


def _svg(text: str) -> str:
    return subprocess.run(  # noqa: S603
        [shutil.which('dot') or 'dot', '-Tsvg'],
        input=text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


needs_dot = pytest.mark.skipif(shutil.which('dot') is None, reason='no Graphviz')


def test_dot_draws_a_node_per_spec_and_an_edge_per_fit() -> None:
    masking = _spec('masking', outputs={'mask': (Mask, ...)})
    iofq = _spec(
        'iofq',
        {'centre': (Centre | Referenced[Centre], Centre()), 'bins': (int, 10)},
        {'iofq': (int, ...), 'transmission': (float, ...)},
    )
    assert dot([CENTRE, masking, iofq]) == '\n'.join(
        [
            'digraph {',
            '  rankdir=LR',
            '  node [shape=record]',
            '  "centre/v1" [label="{Centre\\ncentre|{<o0> centre}}"]',
            '  "masking/v1" [label="{Masking\\nmasking|{<o0> mask}}"]',
            '  "iofq/v1" [label="{{<i0> centre}|Iofq\\niofq'
            '|{<o0> iofq|<o1> transmission}}"]',
            '  "centre/v1":o0:e -> "iofq/v1":i0:w [style=dashed]',
            '}',
        ]
    )


def test_dot_draws_an_edge_solid_if_only_a_reference_fills_the_parameter() -> None:
    iofq = _spec(
        'iofq',
        {
            'centre': (Referenced[Centre] | None, None),
            'mask': (Referenced[Mask], ...),
        },
    )
    masking = _spec('masking', outputs={'mask': (Mask, ...)})
    lines = dot([CENTRE, masking, iofq]).splitlines()
    assert '  "centre/v1":o0:e -> "iofq/v1":i0:w [style=dashed]' in lines
    assert '  "masking/v1":o0:e -> "iofq/v1":i1:w' in lines


def test_dot_labels_an_edge_from_an_element_of_an_output() -> None:
    scan = _spec('scan', outputs={'centres': (list[Centre], ...)})
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert '  "scan/v1":o0:e -> "iofq/v1":i0:w [label="[]"]' in dot([scan, iofq])


def test_dot_rejects_two_specs_of_one_name_and_version() -> None:
    with pytest.raises(ValueError, match='centre/v1: two specs'):
        dot([CENTRE, CENTRE])


@needs_dot
def test_dot_escapes_what_is_special_in_a_record_label() -> None:
    title = 'A {b} | <c> "d" \\e'
    spec = WorkflowSpec(
        name='odd',
        version=1,
        title=title,
        description='A toy.',
        params=create_model(
            'P', rows=(list[create_model('R', c=(Referenced[Centre], ...))], [])
        ),
        outputs=create_model('O', n=(int, ...)),
    )
    text = dot([spec])
    assert (
        r'  "odd/v1" [label="{{<i0> rows[].c}|A \{b\} \| \<c\> \"d\" \\e\nodd|' in text
    )
    svg = _svg(text)
    for shown in ('A {b} | &lt;c&gt; &quot;d&quot; \\e', 'rows[].c'):
        assert shown in svg


@needs_dot
def test_dot_is_accepted_by_graphviz_for_a_self_edge_and_nested_positions() -> None:
    settings = create_model('Settings', centre=(Referenced[Centre], ...))
    row = create_model('Row', mask=(Referenced[Mask], ...))
    refine = _spec(
        'refine',
        {
            'start': (Centre | Referenced[Centre], Centre()),
            'settings': (settings, ...),
            'rows': (list[row], []),
            'mask': (Annotated[Given | Find, Field(discriminator='kind')], Given()),
        },
        {'centre': (Centre, ...), 'found': (Mask, ...)},
    )
    text = dot([refine])
    assert '"refine/v1":o0:e -> "refine/v1":i0:w' in text
    svg = _svg(text)
    for position in ('start', 'settings.centre', 'rows[].mask', 'mask.find.mask'):
        assert position in svg
