# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""An application as one object, and the batches a new workspace gets."""

from dataclasses import replace
from typing import Any

import pandas as pd
import pytest
from ess.batch import App, BatchManager, FirstBatch, Intake, RowSource
from ess.batch.app import create_first, imported_app
from ess.batch.definition import SOURCE
from pydantic import BaseModel

from ess.apps.plotting import Curve, View
from ess.spec import function_binding

from .toys import CHAINED, FIND, FROM_RUNS, PLAIN, TEXT

FIND_FIRST = FirstBatch(source='samples', spec=FIND, title='Find')
PAIRS_FIRST = FirstBatch(source='pairs', spec=PLAIN, title='Pairs')
CHAIN_FIRST = FirstBatch(
    source='offset-by',
    spec=PLAIN,
    title='Chain',
    follow=True,
    reads={'find': 'Find'},
)
RUNS_FIRST = FirstBatch(source='runs', spec=FIND, title='Runs')
PAIRED_FIRST = FirstBatch(
    source='paired', spec=PLAIN, title='Paired', reads={'runs': 'Runs'}
)
SOURCES = {**CHAINED, **FROM_RUNS}


def test_a_first_batch_reads_the_first_batches_that_its_reads_state_by_title(
    manager: BatchManager,
) -> None:
    intake = Intake(manager, sources=SOURCES)
    shifted = FirstBatch(
        source='shifted',
        spec=PLAIN,
        title='Shifted',
        follow=True,
        reads={'find': 'Find', 'runs': 'Runs'},
    )

    create_first(intake, [FIND_FIRST, RUNS_FIRST, PAIRED_FIRST, shifted])

    labels = {h.title: label for label, h in manager.headers().items()}
    read = {
        title: SOURCE.load(manager.definitions, label).upstream
        for title, label in labels.items()
    }
    assert read == {
        'Find': {},
        'Runs': {},
        'Paired': {'runs': labels['Runs']},
        'Shifted': {'runs': labels['Runs'], 'find': labels['Find']},
    }
    assert intake.following == (labels['Shifted'],)


READS_FIND = {'find': 'Find'}
READS_PAIRS = {'find': 'Pairs'}
RUNS_FIND = {'runs': 'Find'}


class NoFills(BaseModel):
    """The fills of a source that fills no parameter."""


def unused(params: Any) -> Any:
    raise AssertionError('not reduced')


BINDINGS = [function_binding(FIND, unused), function_binding(PLAIN, unused)]
VIEW = View(title='Total', function=unused, returns=Curve)


@pytest.mark.parametrize(
    ('given', 'message'),
    [
        ({'first': {'remote': [FIND_FIRST]}}, "first: 'remote' is no kind of file"),
        (
            {'first': {'scicat': [FirstBatch(source='x', spec=PLAIN, title='X')]}},
            "first\\['scicat'\\]: no row source 'x'",
        ),
        (
            {'first': {'local': [CHAIN_FIRST, FIND_FIRST]}},
            r"^first\['local'\]: 'Chain' reads 'Find' as find, and no first batch "
            'made before it has that title$',
        ),
        (
            {'first': {'local': [FIND_FIRST, FIND_FIRST, CHAIN_FIRST]}},
            r"^first\['local'\]: 'Chain' reads 'Find' as find, and several first "
            'batches made before it have that title$',
        ),
        (
            {'first': {'local': [FIND_FIRST, replace(CHAIN_FIRST, reads={})]}},
            r"^first\['local'\]: 'Chain': its source offset-by reads a batch as "
            'find: give the title of that batch in reads$',
        ),
        (
            {'first': {'local': [FIND_FIRST, replace(FIND_FIRST, reads=READS_FIND)]}},
            r"^first\['local'\]: 'Find' reads a batch as find, and its source "
            'samples reads no batch of that name$',
        ),
        (
            {
                'first': {
                    'local': [PAIRS_FIRST, replace(CHAIN_FIRST, reads=READS_PAIRS)]
                }
            },
            r"^first\['local'\]: 'Chain' cannot read 'Pairs' as find: no output of "
            'plain fits offset, which accepts Offset$',
        ),
        (
            {'first': {'local': [FIND_FIRST, replace(PAIRED_FIRST, reads=RUNS_FIND)]}},
            r"^first\['local'\]: 'Paired' cannot read 'Find' as runs: it has no "
            'column role: add the column to its batch table, or read another batch; '
            'it has no column name: ',
        ),
        (
            {'bindings': [function_binding(PLAIN, unused)]},
            '^sources: offset-by reads outputs of a batch as find, and no spec bound '
            'has exactly one output that fits each field of OffsetReads typed '
            r'Referenced\[T\]$',
        ),
        (
            {'first': {'local': [FIND_FIRST]}, 'bindings': []},
            'first: no binding of find',
        ),
        ({'staged': ['nope']}, 'staged: no binding of nope'),
        ({'views': {'nope': [VIEW]}}, 'views: no binding of nope'),
        ({'views': {PLAIN.name: []}}, f'views: {PLAIN.name} has no view'),
        (
            {'views': {PLAIN.name: [VIEW, VIEW]}},
            f'views: {PLAIN.name} has two views titled Total',
        ),
        ({'writers': {'nope': []}}, 'writers: no binding of nope'),
        (
            {'writers': {PLAIN.name: [replace(TEXT, outputs=('iofq',))]}},
            f'^writers: text reads iofq, which {PLAIN.name} does not output$',
        ),
        (
            {'writers': {PLAIN.name: [TEXT, TEXT]}},
            f'^writers: two writers of {PLAIN.name} have the format text$',
        ),
        (
            {'description_templates': {'nope': 'A'}},
            'description_templates: no binding of nope',
        ),
        ({'summaries': {'nope': str}}, 'summaries: no binding of nope'),
    ],
)
def test_an_app_is_refused_where_its_parts_do_not_fit(
    given: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        App(**{'title': 'Toy', 'bindings': BINDINGS, 'sources': SOURCES, **given})


def test_an_app_is_refused_a_spec_named_like_an_export_spec() -> None:
    named = FIND.model_copy(update={'name': 'export-files-mine'})
    with pytest.raises(ValueError, match='export-files-mine starts like'):
        App(title='Toy', bindings=[function_binding(named, unused)])


def test_a_first_batch_reads_a_parameter_column_of_the_first_batch_read() -> None:
    class Thick(BaseModel):
        thickness: float | None

    def thick(pairs: pd.DataFrame) -> pd.DataFrame:
        return pairs

    source = RowSource(thick, fills=NoFills, reads={'pairs': Thick})
    reading = FirstBatch(
        source='thick', spec=PLAIN, title='Thick', reads={'pairs': 'Pairs'}
    )

    def app(pairs: FirstBatch) -> App:
        return App(
            title='Toy',
            bindings=BINDINGS,
            sources={**CHAINED, 'thick': source},
            first={'local': [pairs, reading]},
        )

    app(replace(PAIRS_FIRST, parameter_columns=['thickness']))
    with pytest.raises(ValueError, match="'Thick' cannot read 'Pairs' as pairs"):
        app(PAIRS_FIRST)


def test_a_source_that_reads_only_columns_of_a_batch_needs_no_spec_bound() -> None:
    App(title='Toy', bindings=[], sources={'paired': FROM_RUNS['paired']})


@pytest.mark.parametrize(
    ('name', 'message'),
    [
        ('ess.batch.web.demo', 'name it as package.module:NAME'),
        ('ess.batch.nowhere:APP', 'cannot import ess.batch.nowhere'),
        ('ess.batch.web.demo:NOWHERE', 'the module ess.batch.web.demo has no NOWHERE'),
        ('ess.batch.web.demo:IOFQ', 'is a WorkflowSpec, not an application'),
    ],
)
def test_an_app_is_named_by_module_and_attribute(name: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        imported_app(name)
