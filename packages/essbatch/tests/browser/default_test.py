# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""An empty cell of a pick column that shows the setting, in Chromium."""

from typing import Any

import pandas as pd
import pytest
from ess.batch import Batch, BatchManager

from ess.spec import FileRef

from ..toys import STAGED, edit
from .conftest import cell, editor


@pytest.fixture
def label(manager: BatchManager) -> str:
    """A batch whose column ``transmission`` has a setting, run 1001."""
    return manager.create(
        STAGED.name,
        title='Set',
        label='set',
        parameter_columns=['sample', 'transmission'],
        settings={'transmission': FileRef(file='run:1001')},
    ).label


def test_enter_on_an_empty_cell_that_shows_the_setting_writes_nothing(
    page: Any, batch: Batch
) -> None:
    edit(batch, '3', transmission=None)
    before = batch.table()
    cell(page, 'oil', 'transmission').filter(has_text='1001').click()
    editor(page).wait_for()
    editor(page).press('Enter')

    page.wait_for_selector('.choices', state='detached')
    pd.testing.assert_frame_equal(batch.table(), before)
    assert page.locator('#message:has-text("no option matches")').count() == 0
