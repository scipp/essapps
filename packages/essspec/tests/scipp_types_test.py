# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
import pydantic
import pytest
import scipp as sc

from ess.spec.scipp_types import ScalarVariable


class Info(pydantic.BaseModel, arbitrary_types_allowed=True):
    temperature: ScalarVariable


def test_a_scalar_variable_field_accepts_a_scalar_and_rejects_an_array() -> None:
    assert Info(temperature=sc.scalar(293.0, unit='K')).temperature.value == 293.0
    with pytest.raises(pydantic.ValidationError, match='expected a scalar'):
        Info(temperature=sc.arange('time', 3.0, unit='K'))
