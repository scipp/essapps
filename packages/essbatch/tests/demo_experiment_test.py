# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
from ess.batch.demo_experiment import SAMPLES, measurements


def test_the_samples_are_measured_again_under_numbered_names() -> None:
    groups = measurements(len(SAMPLES) + 2)

    runs = [run for group in groups for run in group]
    samples = [run.sample for run in runs if run.role == 'sample']
    assert samples[-2:] == ['SDS 10 mM in D2O #2', 'SDS 50 mM in D2O #2']
    assert len({run.number for run in runs}) == len(runs)
