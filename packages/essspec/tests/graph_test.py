# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
An output may fill a parameter of another spec, or of its own, where it fits
a ``Referenced[T]`` field at any depth.

The toy specs are made by ``_spec``, from fields as ``create_model`` takes
them. ``Centre`` and ``Mask`` are groups that an output may be.
"""

from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, create_model

from ess.spec import Referenced, SpecGraph, WorkflowSpec
from ess.spec.graph import Edge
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
    return [str(e) for e in SpecGraph(specs).edges]


def test_an_output_fills_a_referenced_parameter_of_its_type() -> None:
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    assert SpecGraph([CENTRE, iofq]).edges == [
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
    graph = SpecGraph([scan, iofq])
    assert all(e.element for e in graph.edges)
    assert graph.text() == (
        'scan/v1:by_bank[] -> iofq/v1:centre\nscan/v1:centres[] -> iofq/v1:centre\n'
    )


def test_two_specs_may_produce_the_output_that_fills_one_parameter() -> None:
    other = _spec('other', outputs={'found': (Centre, ...)})
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    graph = SpecGraph([CENTRE, other, iofq])
    assert [(e.producer, e.output) for e in graph.producers('iofq/v1', 'centre')] == [
        ('centre/v1', 'centre'),
        ('other/v1', 'found'),
    ]


def test_an_output_may_fill_a_parameter_of_its_own_spec() -> None:
    refine = _spec(
        'refine',
        {'start': (Centre | Referenced[Centre], Centre())},
        {'centre': (Centre, ...)},
    )
    graph = SpecGraph([refine])
    assert _edges(refine) == ['refine/v1:centre -> refine/v1:start']
    assert graph.consumers('refine/v1', 'centre') == graph.edges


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


def test_two_specs_of_one_name_and_version_are_rejected() -> None:
    with pytest.raises(ValueError, match='centre/v1: two specs'):
        SpecGraph([CENTRE, CENTRE])


def test_text_and_mermaid_list_the_specs_in_sorted_order() -> None:
    iofq = _spec('iofq', {'centre': (Referenced[Centre], ...)})
    graph = SpecGraph([iofq, CENTRE])
    assert graph.text() == 'centre/v1:centre -> iofq/v1:centre\n'
    assert graph.mermaid() == (
        'flowchart LR\n'
        '    s0["Centre<br/>centre/v1"]\n'
        '    s1["Iofq<br/>iofq/v1"]\n'
        '    s0 -- "centre -> centre" --> s1\n'
    )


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
