# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
from pathlib import Path

import pytest
import scipp as sc
from ess.instruments.loki.specs import BeamCentre, Corrections
from ess.loki import data
from ess.loki.larmor_workflow import LokiAtLarmorWorkflow
from ess.sans.types import (
    BackgroundRun,
    BackgroundSubtractedIofQ,
    BeamCenter,
    CorrectForGravity,
    DirectBeamFilename,
    EmptyBeamRun,
    Filename,
    PixelMaskFilenames,
    QBins,
    ReturnEvents,
    SampleRun,
    TransmissionRun,
    UncertaintyBroadcastMode,
    WavelengthBins,
)

from ess.spec.parameters import QEdges, WavelengthEdges

# The fixtures that hold files of esssans' tutorial or test data, or values
# computed from them.
REAL_DATA = frozenset(
    {
        'tutorial_dir',
        'sample',
        'other_sample',
        'mask_file',
        'direct_beam',
        'iofq_values',
        'plain_esssans_iofq',
        'coda_file',
    }
)


def pytest_configure(config: pytest.Config) -> None:
    # Registered here, where it is used, so that a run of the tests of several
    # packages from the root of the repository knows the marker too.
    config.addinivalue_line(
        'markers',
        "real_data: the test downloads esssans' tutorial data and runs real "
        'reductions; CI leaves it out',
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """
    Mark each test that takes a fixture of :data:`REAL_DATA`, directly or
    through another fixture, as ``real_data``. A test that fetches the tutorial
    data by other code carries the mark itself.

    CI leaves these tests out (``-m "not real_data"``): they download the
    tutorial data and run real reductions, which together hold more memory
    than a hosted runner has.
    """
    for item in items:
        if REAL_DATA & set(getattr(item, 'fixturenames', ())):
            item.add_marker(pytest.mark.real_data)


@pytest.fixture(scope='session')
def tutorial_centre() -> BeamCentre:
    """The beam centre that esssans' tutorial workflow holds for run 60339."""
    return BeamCentre(x=-0.02914868, y=-0.01816138, z=4.11610)


@pytest.fixture(scope='session')
def tutorial_dir() -> Path:
    """The folder of the tutorial runs that the tests of a folder of files use."""
    runs = (
        data.loki_tutorial_sample_run_60339,
        data.loki_tutorial_sample_run_60250,
        data.loki_tutorial_agbeh_sample_run,  # 60387
        data.loki_tutorial_agbeh_transmission_run,  # 60386
        data.loki_tutorial_sample_transmission_run,  # 60394
        data.loki_tutorial_background_run_60393,
        data.loki_tutorial_run_60392,
    )
    folders = {Path(download()).parent for download in runs}
    assert len(folders) == 1
    return folders.pop()


@pytest.fixture(scope='session')
def sample() -> Path:
    return Path(data.loki_tutorial_sample_run_60339())


@pytest.fixture(scope='session')
def other_sample() -> Path:
    return Path(data.loki_tutorial_sample_run_60250())


@pytest.fixture(scope='session')
def mask_file() -> Path:
    return Path(data.loki_tutorial_mask_filenames()[0])


@pytest.fixture(scope='session')
def iofq_values(tutorial_centre: BeamCentre) -> dict[str, object]:
    """The values of I(Q) other than its masks and direct beam, as esssans' tutorial."""
    return {
        'sample': Path(data.loki_tutorial_sample_run_60339()),
        'sample_transmission': Path(data.loki_tutorial_sample_transmission_run()),
        'can': Path(data.loki_tutorial_background_run_60393()),
        'can_transmission': Path(data.loki_tutorial_run_60392()),
        'empty_beam': Path(data.loki_tutorial_run_60392()),
        'beam_centre': tutorial_centre,
        'wavelength': WavelengthEdges(start=1.0, stop=13.0, num_bins=200),
        'q': QEdges(start=0.01, stop=0.3, num_bins=100),
        'corrections': Corrections(gravity=True, uncertainties='upper_bound'),
    }


@pytest.fixture(scope='session')
def direct_beam() -> Path:
    return Path(data.loki_tutorial_direct_beam_all_pixels())


@pytest.fixture(scope='session')
def plain_esssans_iofq(
    mask_file: Path, direct_beam: Path, tutorial_centre: BeamCentre
) -> sc.DataArray:
    """I(Q) as esssans computes it, reading the masks from their files."""
    workflow = LokiAtLarmorWorkflow()
    workflow[WavelengthBins] = sc.linspace(
        'wavelength', 1.0, 13.0, 201, unit='angstrom'
    )
    workflow[QBins] = sc.linspace('Q', 0.01, 0.3, 101, unit='1/angstrom')
    workflow[CorrectForGravity] = True
    workflow[UncertaintyBroadcastMode] = UncertaintyBroadcastMode.upper_bound
    workflow[ReturnEvents] = False
    workflow[DirectBeamFilename] = str(direct_beam)
    workflow[BeamCenter] = sc.vector(
        [tutorial_centre.x, tutorial_centre.y, tutorial_centre.z], unit='m'
    )
    workflow[Filename[SampleRun]] = str(data.loki_tutorial_sample_run_60339())
    workflow[Filename[BackgroundRun]] = str(data.loki_tutorial_background_run_60393())
    workflow[Filename[TransmissionRun[SampleRun]]] = str(
        data.loki_tutorial_sample_transmission_run()
    )
    workflow[Filename[TransmissionRun[BackgroundRun]]] = str(
        data.loki_tutorial_run_60392()
    )
    workflow[Filename[EmptyBeamRun]] = str(data.loki_tutorial_run_60392())
    workflow[PixelMaskFilenames] = [str(mask_file)]
    return workflow.compute(BackgroundSubtractedIofQ)
