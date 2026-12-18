# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A column shown from the rows of a batch read, in Chromium."""

from typing import Any

from ess.batch import BatchManager, Intake
from ess.batch.web import Pages

from ..toys import FIND, JUDGED, PLAIN, Measure
from .conftest import chain_page


def test_a_cell_shown_from_a_batch_read_is_edited_there(
    browser: Any, manager: BatchManager, sample: Measure
) -> None:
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

    with chain_page(browser, Pages(intake, interval=0.2), 'pairs') as page:
        row = page.locator('#rows .tabulator-row', has_text='sds')
        shown = row.locator('.tabulator-cell[tabulator-field="shown.verdict.value"]')
        header = page.locator('#rows .tabulator-col', has_text='Verdict')
        shown.click()
        page.locator('.choices [role=option]', has_text='bad').click()
        shown.filter(has_text='bad').wait_for()

        assert header.inner_text().split() == ['Verdict', 'from', 'Runs']
    assert manager.batch('runs').table().at['2', 'verdict'] == 'bad'
