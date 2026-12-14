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
from ess.batch import FilesTable, RowSource
from ess.batch.workflow_map import (
    BatchChoice,
    BatchRead,
    MadeFrom,
    WorkflowMap,
    WorkflowNode,
    workflow_map,
)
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


class Runs(BaseModel):
    run: RunFile


class ReadMasks(BaseModel):
    masks: Referenced[Masks]


def _no_rows(files: pd.DataFrame, read: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame()


def _reading(fills: type[BaseModel], read: type[BaseModel]) -> RowSource:
    """A source that fills ``fills`` from the files table and a batch, ``read``."""
    return RowSource(_no_rows, fills=fills, reads={'files': FilesTable(), 'read': read})


MASKED_RUNS = _reading(MaskedRuns, ReadMasks)
"""A source of I(Q) that fills its masks from a batch of masks, of either workflow."""


@pytest.fixture
def mapped() -> WorkflowMap:
    return workflow_map(SPECS, {'masked-runs': MASKED_RUNS}, [], set())


def node(mapped: WorkflowMap, name: str) -> WorkflowNode:
    (found,) = (n for n in mapped.nodes if n.name == name)
    return found


def givers(mapped: WorkflowMap, name: str) -> dict[str, dict[str, list[str]]]:
    """The givers of each position of the node ``name``, by parameter."""
    return {
        need.name: {
            p.position: [f'{g.output} of {g.spec}' for g in p.givers]
            for p in need.positions
        }
        for need in node(mapped, name).needs
    }


def test_a_need_has_its_positions_with_the_outputs_that_may_fill_them_by_column(
    mapped: WorkflowMap,
) -> None:
    assert givers(mapped, 'centre') == {
        'detector': {'detector': ['detector of detector']},
        'masks': {'masks': ['masks of masks', 'masks of create']},
    }


def test_a_parameter_that_holds_files_only_is_a_need_without_a_position(
    mapped: WorkflowMap,
) -> None:
    assert givers(mapped, 'iofq')['run'] == {}
    assert givers(mapped, 'histogram') == {'run': {}}


def test_a_position_inside_a_parameter_belongs_to_the_need_of_that_parameter() -> None:
    row = create_model('Row', mask=(Referenced[Masks], ...))
    settings = create_model('Settings', base=(Masks | Referenced[Masks] | None, None))
    nested = _spec(
        'nested',
        {'rows': (list[row], []), 'settings': (settings, ...)},
        {'n': (int, ...)},
    )

    mapped = workflow_map([MASKS, nested], {}, [], set())

    assert givers(mapped, 'nested') == {
        'rows': {'rows[].mask': ['masks of masks']},
        'settings': {'settings.base': ['masks of masks']},
    }


def test_an_output_that_fills_its_own_workflow_is_a_giver_of_its_node(
    mapped: WorkflowMap,
) -> None:
    assert givers(mapped, 'create')['base'] == {
        'base': ['masks of masks', 'masks of create']
    }


def test_a_position_is_optional_if_it_also_accepts_a_value_or_none(
    mapped: WorkflowMap,
) -> None:
    optional = {
        (n.name, p.position): p.optional
        for n in mapped.nodes
        for need in n.needs
        for p in need.positions
    }

    assert optional[('iofq', 'centre')] is True
    assert optional[('create', 'base')] is True
    assert optional[('iofq', 'masks')] is False
    assert optional[('centre', 'detector')] is False


def filled(mapped: WorkflowMap) -> list[str]:
    """The givers that a row source fills, as ``'output of spec -> node:position'``."""
    return [
        f'{g.output} of {g.spec} -> {n.name}:{p.position}'
        for n in mapped.nodes
        for need in n.needs
        for p in need.positions
        for g in p.givers
        if g.filled
    ]


def test_a_giver_is_filled_by_a_source_that_fills_its_parameter_from_its_batch(
    mapped: WorkflowMap,
) -> None:
    assert filled(mapped) == [
        'masks of masks -> iofq:masks',
        'masks of create -> iofq:masks',
    ]


def test_a_source_that_reads_a_batch_but_fills_another_parameter_fills_no_giver() -> (
    None
):
    runs = _reading(Runs, ReadMasks)

    mapped = workflow_map(SPECS, {'runs': runs}, [], set())

    assert node(mapped, 'iofq').sources == ['runs']
    assert filled(mapped) == []


class A(BaseModel):
    a: int = 0


class B(BaseModel):
    b: int = 0


def test_a_giver_is_filled_only_if_the_source_reads_its_output() -> None:
    producer = _spec('producer', {}, {'a': (A, ...), 'b': (B, ...)})
    consumer = _spec(
        'consumer',
        {'x': (Referenced[A], ...), 'y': (Referenced[B], ...)},
        {'n': (int, ...)},
    )

    class Fills(BaseModel):
        x: Referenced[A]
        y: Referenced[B]

    class Reads(BaseModel):
        a: Referenced[A]

    source = _reading(Fills, Reads)

    mapped = workflow_map([producer, consumer], {'s': source}, [], set())

    assert filled(mapped) == ['a of producer -> consumer:x']


def test_a_giver_is_filled_by_a_source_that_reads_its_output_of_any_batch() -> None:
    first = _spec('first', {}, {'a': (A, ...)})
    second = _spec('second', {}, {'b': (B, ...)})
    consumer = _spec(
        'consumer',
        {'x': (Referenced[A], ...), 'y': (Referenced[B], ...)},
        {'n': (int, ...)},
    )

    class Fills(BaseModel):
        x: Referenced[A]
        y: Referenced[B]

    class ReadsA(BaseModel):
        a: Referenced[A]

    class ReadsB(BaseModel):
        b: Referenced[B]
        note: str | None

    source = RowSource(
        lambda one, two: pd.DataFrame(),
        fills=Fills,
        reads={'one': ReadsA, 'two': ReadsB},
    )

    mapped = workflow_map([first, second, consumer], {'s': source}, [], set())

    assert filled(mapped) == ['a of first -> consumer:x', 'b of second -> consumer:y']


def test_a_source_that_reads_only_columns_of_a_batch_fills_no_giver() -> None:
    class Notes(BaseModel):
        note: str | None

    source = RowSource(
        lambda runs: pd.DataFrame(), fills=MaskedRuns, reads={'runs': Notes}
    )

    mapped = workflow_map(SPECS, {'s': source}, [], set())

    assert node(mapped, 'iofq').sources == ['s']
    assert filled(mapped) == []


def test_a_giver_that_is_one_element_of_an_output_is_not_filled() -> None:
    producer = _spec('producer', {}, {'many': (list[A], ...)})
    consumer = _spec('consumer', {'x': (Referenced[A], ...)}, {'n': (int, ...)})

    class Fills(BaseModel):
        x: Referenced[A]

    class Reads(BaseModel):
        many: Referenced[list[A]]

    source = _reading(Fills, Reads)

    mapped = workflow_map([producer, consumer], {'s': source}, [], set())

    (giver,) = node(mapped, 'consumer').needs[0].positions[0].givers
    assert (giver.element, giver.filled) == (True, False)


def test_the_column_is_the_depth_and_the_first_edge_of_a_cycle_stays(
    mapped: WorkflowMap,
) -> None:
    reversed_specs = workflow_map(SPECS[::-1], {}, [], set())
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
    mapped = workflow_map([HISTOGRAM, IOFQ, CREATE], {}, [], set())

    assert {n.name: n.column for n in mapped.nodes} == {
        'create': 0,
        'iofq': 1,
        'histogram': 2,
    }


def test_a_node_states_what_it_needs_gives_and_the_sources_that_fill_it(
    mapped: WorkflowMap,
) -> None:
    create, iofq = node(mapped, 'create'), node(mapped, 'iofq')

    assert [p.name for p in create.needs] == ['centre', 'base']
    assert [o.title for o in create.gives] == ['Masks']
    assert (create.sources, iofq.sources) == ([], ['masked-runs'])


def test_each_batch_is_listed_at_the_node_of_its_workflow() -> None:
    morning = BatchChoice(label='a', title='Morning')
    afternoon = BatchChoice(label='b', title='Afternoon')

    mapped = workflow_map(SPECS, {}, [(morning, IOFQ), (afternoon, IOFQ)], set())

    batches = {n.name: n.batches for n in mapped.nodes if n.batches}
    assert batches == {'iofq': [morning, afternoon]}


def unmet(
    mapped: WorkflowMap, name: str
) -> list[tuple[list[str], list[str], list[str]]]:
    """The unmet needs of the node ``name``: parameters, givers, labels of batches."""
    return [
        ([p.name for p in u.params], u.givers, [b.label for b in u.batches])
        for u in node(mapped, name).unmet
    ]


def test_a_need_that_no_workflow_gives_is_unmet() -> None:
    mapped = workflow_map([MASKS], {}, [], set())

    assert unmet(mapped, 'masks') == [(['detector'], [], [])]


def test_a_need_without_a_batch_of_a_workflow_that_gives_it_is_unmet(
    mapped: WorkflowMap,
) -> None:
    unmet_needs = {n.name: unmet(mapped, n.name) for n in mapped.nodes}

    # A reference that also accepts a value or None, such as the centre of
    # I(Q) or the base of create, is not required.
    assert unmet_needs == {
        'detector': [],
        'masks': [(['detector'], ['detector'], [])],
        'centre': [
            (['detector'], ['detector'], []),
            (['masks'], ['masks', 'create'], []),
        ],
        'create': [(['centre'], ['centre'], [])],
        'iofq': [(['masks'], ['masks', 'create'], [])],
        'histogram': [],
    }


def test_needs_that_the_same_workflows_give_are_unmet_together() -> None:
    both = _spec(
        'both',
        {'a': (Referenced[Masks], ...), 'b': (Referenced[Masks], ...)},
        {'out': (float, ...)},
    )

    mapped = workflow_map([MASKS, both], {}, [], set())

    assert unmet(mapped, 'both') == [(['a', 'b'], ['masks'], [])]


def test_a_need_is_unmet_until_a_batch_of_a_workflow_that_gives_it_has_a_result() -> (
    None
):
    morning = BatchChoice(label='a', title='Morning')
    afternoon = BatchChoice(label='b', title='Afternoon')
    batches = [(morning, MASKS), (afternoon, CREATE)]

    without = workflow_map(SPECS, {}, batches, set())
    met = workflow_map(SPECS, {}, batches, {'b'})

    assert unmet(without, 'iofq') == [(['masks'], ['masks', 'create'], ['a', 'b'])]
    assert unmet(met, 'iofq') == []


# The batches read. A batch of histogram stands for the batch of the runs: no
# output of another workflow fills it, so without a batch read it is last.


class RunNotes(BaseModel):
    run: RunFile
    note: str | None


def _of_runs(read: type[BaseModel]) -> RowSource:
    """A source that fills I(Q) from the columns of a batch, ``read``."""
    return RowSource(
        lambda runs: pd.DataFrame(), fills=MaskedRuns, reads={'runs': read}
    )


RUNS = BatchChoice(label='runs', title='Runs')
MORNING = BatchChoice(label='morning', title='Morning')
AFTERNOON = BatchChoice(label='afternoon', title='Afternoon')
OF_RUNS = MadeFrom('of-runs', {'runs': 'runs'})


def test_a_batch_whose_source_reads_a_batch_lists_it_at_the_node_of_its_workflow() -> (
    None
):
    mapped = workflow_map(
        SPECS,
        {'of-runs': _of_runs(RunNotes)},
        [(RUNS, HISTOGRAM), (MORNING, IOFQ)],
        set(),
        {'morning': OF_RUNS},
    )

    assert node(mapped, 'iofq').reads == [
        BatchRead(
            source='of-runs',
            batch=RUNS,
            spec='histogram',
            columns=['run', 'note'],
            outputs=[],
        )
    ]
    assert node(mapped, 'histogram').reads == []


def test_a_workflow_whose_batch_is_read_is_left_of_the_one_that_reads_it() -> None:
    batches = [(RUNS, HISTOGRAM), (MORNING, IOFQ)]
    sources = {'of-runs': _of_runs(RunNotes)}

    unread = workflow_map(SPECS, sources, batches, set())
    read = workflow_map(SPECS, sources, batches, set(), {'morning': OF_RUNS})

    assert node(unread, 'histogram').column == 5
    assert node(read, 'histogram').column == 0
    assert node(read, 'iofq').column == 4


def test_a_workflow_whose_batch_reads_only_its_own_batches_is_in_the_last_column() -> (
    None
):
    mapped = workflow_map(
        [HISTOGRAM, IOFQ, CREATE],
        {'of-runs': _of_runs(RunNotes)},
        [(RUNS, HISTOGRAM), (MORNING, HISTOGRAM)],
        set(),
        {'morning': OF_RUNS},
    )

    assert {n.name: n.column for n in mapped.nodes} == {
        'create': 0,
        'iofq': 1,
        'histogram': 2,
    }


def test_in_a_column_the_workflow_whose_batch_is_read_comes_first() -> None:
    mapped = workflow_map(
        SPECS,
        {'of-runs': _of_runs(RunNotes)},
        [(RUNS, HISTOGRAM), (MORNING, IOFQ)],
        set(),
        {'morning': OF_RUNS},
    )

    first = [n.name for n in mapped.nodes if n.column == 0]
    assert first == ['histogram', 'detector']


def test_a_batch_read_by_several_batches_of_a_workflow_is_listed_once() -> None:
    mapped = workflow_map(
        SPECS,
        {'of-runs': _of_runs(RunNotes)},
        [(RUNS, HISTOGRAM), (MORNING, IOFQ), (AFTERNOON, IOFQ)],
        set(),
        {'morning': OF_RUNS, 'afternoon': OF_RUNS},
    )

    assert [r.batch for r in node(mapped, 'iofq').reads] == [RUNS]


def test_a_batch_read_for_its_outputs_lists_the_outputs_read() -> None:
    masks = BatchChoice(label='masks', title='Masks')

    mapped = workflow_map(
        SPECS,
        {'masked-runs': MASKED_RUNS},
        [(masks, MASKS), (MORNING, IOFQ)],
        set(),
        {'morning': MadeFrom('masked-runs', {'read': 'masks'})},
    )

    (read,) = node(mapped, 'iofq').reads
    assert (read.spec, read.columns, read.outputs) == ('masks', [], ['masks'])


def test_a_batch_read_that_is_not_among_the_batches_is_left_out() -> None:
    mapped = workflow_map(
        SPECS,
        {'of-runs': _of_runs(RunNotes)},
        [(MORNING, IOFQ)],
        set(),
        {'morning': MadeFrom('of-runs', {'runs': 'removed'})},
    )

    assert node(mapped, 'iofq').reads == []
    assert node(mapped, 'histogram').column == 5


def test_a_batch_read_by_a_source_not_registered_states_no_columns_or_outputs() -> None:
    mapped = workflow_map(
        SPECS,
        {},
        [(RUNS, HISTOGRAM), (MORNING, IOFQ)],
        set(),
        {'morning': MadeFrom('gone', {'runs': 'runs'})},
    )

    (read,) = node(mapped, 'iofq').reads
    assert (read.source, read.columns, read.outputs) == ('gone', [], [])


def test_where_a_batch_read_and_an_output_close_a_cycle_the_batch_read_decides() -> (
    None
):
    # The masks of masks fill I(Q), and a batch of masks reads a batch of I(Q).
    masks = BatchChoice(label='masks', title='Masks')

    class Detectors(BaseModel):
        detector: Referenced[Detector]

    source = RowSource(
        lambda iofq: pd.DataFrame(), fills=Detectors, reads={'iofq': Runs}
    )

    mapped = workflow_map(
        [MASKS, IOFQ],
        {'s': source},
        [(MORNING, IOFQ), (masks, MASKS)],
        set(),
        {'masks': MadeFrom('s', {'iofq': 'morning'})},
    )

    assert {n.name: n.column for n in mapped.nodes} == {'iofq': 0, 'masks': 1}
