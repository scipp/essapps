# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The entry of a list of options that empties a cell, in Chromium."""

from dataclasses import replace
from typing import Any, Literal

import pandas as pd
import pytest
from ess.batch import Batch, BatchManager, Intake

from .. import toys
from .conftest import cell, editor, select

CLEAR = '.choices [role=option].clear'
"""The entry of the open list of options that empties the cell."""


class JudgedNotes(toys.PairNotes):
    # The option '(empty)' is a value like any other, not the entry that empties.
    verdict: Literal['good', 'bad', '(empty)'] | None = None


@pytest.fixture
def intake(manager: BatchManager) -> Intake:
    """The sources of ``toys``, the pairs with the note ``verdict``."""
    judged = replace(toys.PAIRS, notes=JudgedNotes)
    return Intake(manager, sources={**toys.SOURCES, 'pairs': judged})


@pytest.fixture
def judged(page: Any, batch: Batch) -> Any:
    """The page, with the verdict ``good`` on water and oil."""
    toys.edit(batch, '1', verdict='good')
    toys.edit(batch, '3', verdict='good')
    cell(page, 'oil', 'verdict').filter(has_text='good').wait_for()
    return page


def verdicts(batch: Batch) -> list[Any]:
    """The verdicts of water, sds and oil, ``None`` where empty."""
    column = batch.table()['verdict']
    return [None if pd.isna(v) else v for v in column[['1', '2', '3']]]


def test_the_entry_empty_clears_a_cell_by_a_click(judged: Any, batch: Batch) -> None:
    cell(judged, 'water', 'verdict').click()
    judged.click(CLEAR)

    cell(judged, 'water', 'verdict').filter(has_text='—').wait_for()
    assert verdicts(batch) == [None, None, 'good']


def test_the_entry_empty_is_reached_by_arrow_up_and_clears_on_enter(
    judged: Any, batch: Batch
) -> None:
    cell(judged, 'water', 'verdict').click()
    editor(judged).press('ArrowUp')
    assert judged.inner_text('.choices [aria-selected]') == '(empty)'
    assert judged.locator(CLEAR).get_attribute('aria-selected') == 'true'
    editor(judged).press('Enter')

    cell(judged, 'water', 'verdict').filter(has_text='—').wait_for()
    assert verdicts(batch) == [None, None, 'good']


def test_the_entry_empty_clears_all_selected_rows_after_asking(
    judged: Any, batch: Batch
) -> None:
    for name in ['water', 'oil']:
        select(judged, name)
    cell(judged, 'oil', 'verdict').click()
    judged.click(CLEAR)
    asked = judged.locator('#edit-rows[open]')
    assert asked.locator('h3').inner_text() == 'Clear Verdict on the 2 selected rows?'
    asked.locator('button:text-is("On all 2 rows")').click()

    judged.wait_for_selector('#toast:has-text("Verdict set on 2 rows")')
    assert verdicts(batch) == [None, None, None]


def test_typed_text_matches_an_option_named_empty_and_never_the_entry(
    judged: Any, batch: Batch
) -> None:
    cell(judged, 'water', 'verdict').click()
    editor(judged).press_sequentially('empty')
    assert judged.locator('.choices [role=option]').all_inner_texts() == ['(empty)']
    assert judged.locator(CLEAR).count() == 0
    editor(judged).press('Enter')

    cell(judged, 'water', 'verdict').filter(has_text='(empty)').wait_for()
    assert verdicts(batch) == ['(empty)', None, 'good']


def test_enter_on_an_untouched_editor_changes_nothing(
    judged: Any, batch: Batch
) -> None:
    before = batch.table()
    cell(judged, 'water', 'verdict').click()
    judged.locator(CLEAR).wait_for()
    editor(judged).press('Enter')

    judged.wait_for_selector('.choices', state='detached')
    pd.testing.assert_frame_equal(batch.table(), before)


def test_an_empty_cell_lists_no_entry_empty(judged: Any) -> None:
    cell(judged, 'sds', 'verdict').click()

    judged.locator('.choices [role=option]', has_text='good').wait_for()
    assert judged.locator(CLEAR).count() == 0


def test_the_entry_empty_clears_a_value_that_is_no_longer_an_option(
    judged: Any, batch: Batch
) -> None:
    toys.edit(batch, '1', verdict='gone')
    cell(judged, 'water', 'verdict').filter(has_text='gone').click()
    assert editor(judged).input_value() == 'gone'
    judged.click(CLEAR)

    cell(judged, 'water', 'verdict').filter(has_text='—').wait_for()
    assert verdicts(batch) == [None, None, 'good']


def test_enter_on_a_value_that_is_no_longer_an_option_changes_nothing(
    judged: Any, batch: Batch
) -> None:
    toys.edit(batch, '1', verdict='gone')
    before = batch.table()
    cell(judged, 'water', 'verdict').filter(has_text='gone').click()
    judged.locator(CLEAR).wait_for()
    editor(judged).press('Enter')

    judged.wait_for_selector('.choices', state='detached')
    pd.testing.assert_frame_equal(batch.table(), before)
    assert judged.locator('#message:has-text("no option matches")').count() == 0
