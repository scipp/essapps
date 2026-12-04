# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""An application as one object, and the batches a new workspace gets."""

from typing import Any

import pytest
from ess.batch import App, BatchManager, FirstBatch, Intake
from ess.batch.app import create_first, imported_app
from ess.batch.definition import SOURCE

from ess.apps.plotting import Curve, View
from ess.spec import function_binding

from .toys import CHAINED, FIND, PLAIN

FIND_FIRST = FirstBatch(source='samples', spec=FIND, title='Find')
PAIRS_FIRST = FirstBatch(source='pairs', spec=PLAIN, title='Pairs')
CHAIN_FIRST = FirstBatch(source='offset-by', spec=PLAIN, title='Chain', follow=True)


def test_a_first_batch_reads_the_last_one_made_before_it_that_its_source_can_read(
    manager: BatchManager,
) -> None:
    intake = Intake(manager, sources=CHAINED)

    create_first(intake, [FIND_FIRST, CHAIN_FIRST])

    labels = {h.title: label for label, h in manager.headers().items()}
    assert SOURCE.load(manager.definitions, labels['Chain']).upstream == labels['Find']
    assert intake.following == (labels['Chain'],)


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
            'offset-by reads a batch, and it can read none made before it$',
        ),
        (
            {'first': {'local': [PAIRS_FIRST, CHAIN_FIRST]}},
            'offset-by reads a batch, and it can read none made before it$',
        ),
        (
            {'bindings': [function_binding(PLAIN, unused)]},
            'sources: offset-by reads a batch, and no spec bound has exactly one '
            'output that fits each field of OffsetReads',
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
            {'description_templates': {'nope': 'A'}},
            'description_templates: no binding of nope',
        ),
    ],
)
def test_an_app_is_refused_where_its_parts_do_not_fit(
    given: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        App(**{'title': 'Toy', 'bindings': BINDINGS, 'sources': CHAINED, **given})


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
