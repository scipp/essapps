# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A column shown from the rows of a batch read, in Chromium."""

from typing import Any

import pytest
from ess.batch import BatchManager, Intake
from ess.batch.web import Pages

from ..toys import FIND, JUDGED, PLAIN, Measure
from .conftest import chain_page


@pytest.fixture
def intake(manager: BatchManager, sample: Measure) -> Intake:
    """Runs of water (1) and sds (2), and Pairs, which shows their verdict."""
    sample(1, 'water')
    sample(2, 'sds')
    intake = Intake(manager, sources=JUDGED)
    intake.create(FIND.name, title='Runs', source='runs', label='runs')
    intake.create(
        PLAIN.name,
        title='Pairs',
        source='paired',
        label='pairs',
        upstream={'runs': 'runs'},
    )
    return intake


def set_verdict_of_sds(page: Any) -> None:
    """Set the verdict shown in the row of sds to bad."""
    row = page.locator('#rows .tabulator-row', has_text='sds')
    shown = row.locator('.tabulator-cell[tabulator-field="shown.verdict.value"]')
    shown.click()
    page.locator('.choices [role=option]', has_text='bad').click()
    shown.filter(has_text='bad').wait_for()


def test_a_cell_shown_from_a_batch_read_is_edited_there(
    browser: Any, intake: Intake
) -> None:
    with chain_page(browser, Pages(intake, interval=0.2), 'pairs') as page:
        header = page.locator('#rows .tabulator-col', has_text='Verdict')
        set_verdict_of_sds(page)

        assert header.inner_text().split() == ['Verdict', 'from', 'Runs']
    assert intake.manager.batch('runs').table().at['2', 'verdict'] == 'bad'


def test_an_edit_of_a_cell_shown_asks_whether_to_write_all_rows_checked(
    browser: Any, intake: Intake
) -> None:
    with chain_page(browser, Pages(intake, interval=0.2), 'pairs') as page:
        page.click('#rows .tabulator-header input[type=checkbox]')
        row = page.locator('#rows .tabulator-row', has_text='sds')
        row.locator('.tabulator-cell[tabulator-field="shown.verdict.value"]').click()
        page.locator('.choices [role=option]', has_text='bad').click()
        page.click('#edit-rows[open] button:text-is("On all 2 rows")')
        shown = page.locator('.tabulator-cell[tabulator-field="shown.verdict.value"]')
        shown.filter(has_text='bad').nth(1).wait_for()

    verdicts = intake.manager.batch('runs').table()['verdict']
    assert verdicts[['1', '2']].tolist() == ['bad', 'bad']


def test_a_cell_shown_whose_value_is_no_longer_an_option_is_emptied_there(
    browser: Any, intake: Intake
) -> None:
    runs = intake.manager.batch('runs')
    table = runs.table()
    table.loc['2', 'verdict'] = 'gone'
    runs.set_table(table)
    with chain_page(browser, Pages(intake, interval=0.2), 'pairs') as page:
        row = page.locator('#rows .tabulator-row', has_text='sds')
        shown = row.locator('.tabulator-cell[tabulator-field="shown.verdict.value"]')
        shown.filter(has_text='gone').click()
        page.click('.choices [role=option].clear')
        shown.filter(has_text='—').wait_for()

    assert intake.manager.batch('runs').table()['verdict'].isna()['2']
