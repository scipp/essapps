# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""How a person writes the settings of a batch in a template."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from ess.batch import Batch
from ess.batch.templates import checked_settings, load_template

from ess.apps import SpecId, Template, file
from ess.spec import FileRef

from . import toys

# The settings of a batch


def test_a_file_of_a_template_is_named_as_in_a_cell() -> None:
    template = Template(toys.SERIES, params={'runs': [60339, 'path:mask.xml']})

    assert checked_settings(toys.SERIES, template) == {
        'runs': [file(run=60339), FileRef(file='path:mask.xml')]
    }


def test_a_setting_of_a_template_at_a_column_is_read_and_kept_out_of_the_template(
    batch: Batch,
) -> None:
    params = {'thickness': 2.0, 'binning': {'bins': 3}}
    template = Template(toys.STAGED, params=params, blanks=())

    settings = checked_settings(batch.spec, template)
    frame = batch.table()
    made = Batch(batch.client, batch.spec, label='b', settings=settings, table=frame)

    assert settings == params
    assert made.settings == params
    assert made.template() == Template(
        toys.STAGED, params={'binning': {'bins': 3}}, blanks=toys.COLUMNS
    )


@pytest.mark.parametrize(
    ('spec', 'message'),
    [
        (toys.PLAIN, 'it holds the settings of plain, not staged'),
        (
            SpecId(name='staged', version=2),
            'it holds the settings of version 2 of staged, not of version 1',
        ),
    ],
    ids=['other-spec', 'other-version'],
)
def test_a_template_of_another_spec_or_version_is_refused_saying_why(
    batch: Batch, spec: Any, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        checked_settings(batch.spec, Template(spec, blanks=toys.COLUMNS))


def test_a_template_is_loaded_from_yaml(tmp_path: Path) -> None:
    path = tmp_path / 'template.yaml'
    path.write_text(
        yaml.safe_dump(
            {
                'spec': {'name': 'plain', 'version': 1},
                'blanks': ['sample'],
                'params': {'thickness': 2.0, 'transmission': 7},
            }
        )
    )

    assert load_template(path) == Template(
        toys.PLAIN, params={'thickness': 2.0, 'transmission': 7}, blanks=['sample']
    )


def test_a_template_may_leave_out_the_blanks_and_the_params(tmp_path: Path) -> None:
    path = tmp_path / 'template.yaml'
    path.write_text('spec: {name: plain, version: 1}')

    assert load_template(path) == Template(toys.PLAIN)


def test_a_template_whose_params_are_all_commented_out_has_none(
    tmp_path: Path,
) -> None:
    path = tmp_path / 'template.yaml'
    path.write_text('spec: {name: plain, version: 1}\nparams:\n  #sample:\n')

    assert load_template(path) == Template(toys.PLAIN)
