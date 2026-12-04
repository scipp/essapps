# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import pytest
from ess.instruments.loki import specs
from ess.instruments.loki.specs import AngleRange, BeamCentre
from pydantic import TypeAdapter, ValidationError

from ess.spec import WorkflowSpec
from ess.spec.testing import check_digests, check_edges

DIGESTS = Path(__file__).with_name('spec_digests.json')
EDGES = Path(__file__).with_name('spec_edges.txt')
SPECS = [s for s in vars(specs).values() if isinstance(s, WorkflowSpec)]


def test_specs_load_without_the_workflow_package() -> None:
    code = (
        'import sys, ess.instruments.loki.specs;'
        "sys.exit(any(m.startswith(('ess.sans', 'ess.loki', 'sciline'))"
        ' for m in sys.modules))'
    )
    result = subprocess.run([sys.executable, '-c', code], check=False)  # noqa: S603
    assert result.returncode == 0


def test_each_spec_has_the_digest_kept_for_its_version() -> None:
    check_digests(SPECS, DIGESTS)


def test_the_outputs_that_may_fill_each_parameter_are_those_kept() -> None:
    check_edges(SPECS, EDGES)


@pytest.mark.parametrize('z', [0.0, -1.0])
def test_a_beam_centre_without_a_distance_from_the_sample_is_refused(z: float) -> None:
    with pytest.raises(ValidationError, match='greater than 0'):
        BeamCentre(x=0.01, y=0.01, z=z)


@pytest.mark.parametrize(('start', 'stop'), [(-1.0, 1.0), (1.0, 181.0)])
def test_an_angle_range_outside_0_to_180_degrees_is_refused(
    start: float, stop: float
) -> None:
    with pytest.raises(ValidationError):
        AngleRange(start=start, stop=stop)


@pytest.mark.parametrize(('start', 'stop'), [(2.0, 1.0), (1.0, 1.0)])
def test_an_angle_range_that_holds_no_angle_is_refused(
    start: float, stop: float
) -> None:
    with pytest.raises(ValidationError, match='must exceed'):
        AngleRange(start=start, stop=stop)


def test_banks_are_kept_in_bank_order_whatever_order_they_are_given() -> None:
    field = specs.IofQParams.model_fields['banks']
    adapter = TypeAdapter(Annotated[field.annotation, *field.metadata])
    assert adapter.validate_python(['loki_detector_1', 'loki_detector_0']) == [
        'loki_detector_0',
        'loki_detector_1',
    ]
