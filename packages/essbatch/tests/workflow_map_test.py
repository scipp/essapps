# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The map of the workflows, on toy specs shaped as LoKI's: a detector, masks
of it, a beam centre that reads the masks, masks created around a centre,
and I(Q) of masks and a centre. A histogram is chained to nothing.
"""

from typing import Any

import pandas as pd
import pytest
from ess.batch import RowSource
from ess.batch.web.models import BatchChoice, WorkflowMap
from ess.batch.web.workflow_map import workflow_map
from pydantic import BaseModel, create_model

from ess.spec import Referenced, RunFile, WorkflowSpec


class Detector(BaseModel):
    pixels: int = 0


class Masks(BaseModel):
    pixels: list[int] = []


class Centre(BaseModel):
    x: float = 0.0


def _spec(
    name: str, params: dict[str, Any], outputs: dict[str, Any]
) -> WorkflowSpec[Any, Any]:
    return WorkflowSpec(
        name=name,
        version=1,
        title=name.title(),
        description='A toy.',
        params=create_model(f'{name}Params', **params),
        outputs=create_model(f'{name}Outputs', **outputs),
    )


DETECTOR = _spec('detector', {'run': (RunFile, ...)}, {'detector': (Detector, ...)})
MASKS = _spec(
    'masks', {'detector': (Referenced[Detector], ...)}, {'masks': (Masks, ...)}
)
CENTRE = _spec(
    'centre',
    {'detector': (Referenced[Detector], ...), 'masks': (Referenced[Masks], ...)},
    {'centre': (Centre, ...)},
)
CREATE = _spec(
    'create',
    {
        'centre': (Referenced[Centre], ...),
        'base': (Masks | Referenced[Masks] | None, None),
        'width': (float, 1.0),
    },
    {'masks': (Masks, ...)},
)
IOFQ = _spec(
    'iofq',
    {
        'run': (RunFile, ...),
        'masks': (Referenced[Masks], ...),
        'centre': (Centre | Referenced[Centre], Centre()),
    },
    {'iofq': (float, ...)},
)
HISTOGRAM = _spec('histogram', {'run': (RunFile, ...)}, {'histogram': (float, ...)})
SPECS = [DETECTOR, MASKS, CENTRE, CREATE, IOFQ, HISTOGRAM]


class MaskedRuns(BaseModel):
    run: RunFile
    masks: Referenced[Masks]


class ReadMasks(BaseModel):
    masks: Referenced[Masks]


MASKED_RUNS = RowSource(
    lambda files, read: pd.DataFrame(), fills=MaskedRuns, reads=ReadMasks
)
"""A source of I(Q) that reads the masks of a batch, of either workflow."""


@pytest.fixture
def mapped() -> WorkflowMap:
    return workflow_map(SPECS, {'masked-runs': MASKED_RUNS}, [])


def edges(mapped: WorkflowMap, kind: str = '') -> list[str]:
    return [
        f'{e.producer} -> {e.consumer}'
        for e in mapped.edges
        if not kind or getattr(e, kind)
    ]


def test_an_edge_joins_two_workflows_with_each_output_and_parameter_it_fills(
    mapped: WorkflowMap,
) -> None:
    (detector_to_centre,) = (
        e for e in mapped.edges if (e.producer, e.consumer) == ('detector', 'centre')
    )

    assert edges(mapped) == [
        'centre -> create',
        'centre -> iofq',
        'create -> centre',
        'create -> iofq',
        'detector -> centre',
        'detector -> masks',
        'masks -> centre',
        'masks -> create',
        'masks -> iofq',
    ]
    assert [(f.output, f.param) for f in detector_to_centre.fills] == [
        ('detector', 'detector')
    ]


def test_an_edge_is_optional_if_each_parameter_it_fills_also_accepts_a_value(
    mapped: WorkflowMap,
) -> None:
    assert edges(mapped, 'optional') == ['centre -> iofq', 'masks -> create']


def test_an_edge_is_filled_if_a_source_of_the_consumer_reads_the_producer(
    mapped: WorkflowMap,
) -> None:
    assert edges(mapped, 'filled') == ['create -> iofq', 'masks -> iofq']


def test_an_output_that_fills_its_own_workflow_is_on_its_node_not_an_edge(
    mapped: WorkflowMap,
) -> None:
    own = {n.name: [(f.output, f.param) for f in n.own] for n in mapped.nodes}

    assert own['create'] == [('masks', 'base')]
    assert 'create -> create' not in edges(mapped)
    assert sum(bool(o) for o in own.values()) == 1


def test_the_column_is_the_depth_and_the_first_edge_of_a_cycle_stays(
    mapped: WorkflowMap,
) -> None:
    reversed_specs = workflow_map(SPECS[::-1], {}, [])
    columns = {n.name: n.column for n in mapped.nodes}

    # create -> centre closes the cycle that centre -> create, listed first, opens.
    assert columns == {
        'detector': 0,
        'masks': 1,
        'centre': 2,
        'create': 3,
        'iofq': 4,
        'histogram': 5,
    }
    assert {n.name: n.column for n in reversed_specs.nodes} == columns
    assert [n.name for n in mapped.nodes] == list(columns)


def test_a_workflow_without_an_edge_is_in_the_last_column() -> None:
    mapped = workflow_map([HISTOGRAM, IOFQ, CREATE], {}, [])

    assert {n.name: n.column for n in mapped.nodes} == {
        'create': 0,
        'iofq': 1,
        'histogram': 2,
    }


def test_a_node_states_what_it_needs_gives_and_the_sources_that_fill_it(
    mapped: WorkflowMap,
) -> None:
    (create,) = (n for n in mapped.nodes if n.name == 'create')
    (iofq,) = (n for n in mapped.nodes if n.name == 'iofq')

    assert [p.name for p in create.needs] == ['centre', 'base']
    assert [o.title for o in create.gives] == ['Masks']
    assert (create.sources, iofq.sources) == ([], ['masked-runs'])


def test_each_batch_is_listed_at_the_node_of_its_workflow() -> None:
    morning = BatchChoice(label='a', title='Morning')
    afternoon = BatchChoice(label='b', title='Afternoon')

    mapped = workflow_map(SPECS, {}, [(morning, IOFQ), (afternoon, IOFQ)])

    batches = {n.name: n.batches for n in mapped.nodes if n.batches}
    assert batches == {'iofq': [morning, afternoon]}


def test_a_node_lists_each_reference_it_requires_with_the_workflows_that_give_it(
    mapped: WorkflowMap,
) -> None:
    required = {n.name: [(r.name, r.givers) for r in n.required] for n in mapped.nodes}

    # A reference that also accepts a value or None, such as the centre of
    # I(Q) or the base of create, is not required.
    assert required == {
        'detector': [],
        'masks': [('detector', ['detector'])],
        'centre': [('detector', ['detector']), ('masks', ['create', 'masks'])],
        'create': [('centre', ['centre'])],
        'iofq': [('masks', ['create', 'masks'])],
        'histogram': [],
    }
