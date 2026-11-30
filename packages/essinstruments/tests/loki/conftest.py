# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest
import sciline
import scipp as sc
from ess import loki
from ess.instruments.loki import bindings
from ess.instruments.loki.copies import copy_run
from ess.instruments.loki.specs import (
    BEAM_CENTRE_BANK,
    BeamCentre,
    CalibratedDetectorParams,
    Corrections,
    DetectorImage,
)
from ess.loki import data
from ess.reduce.masking import write_pixel_masks
from ess.sans.types import (
    BackgroundRun,
    BeamCenter,
    CorrectForGravity,
    DetectorMasks,
    DirectBeam,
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

from ess.apps import FolderFiles
from ess.spec.conversions import edges_to_variable
from ess.spec.parameters import QEdges, WavelengthEdges

# The fixtures that hold files of esssans' test data, or values computed from them.
REAL_DATA = frozenset({'coda_file'})

# The monitors of the coda file count nothing outside 3-10 Å.
WAVELENGTH = WavelengthEdges(start=3.0, stop=10.0, num_bins=35)

BEAM = (0.05, -0.05)
"""Where the beam of :func:`beam_file` hits the rear bank, x and y in m."""

RUNS = {
    'run': SampleRun,
    'transmission': TransmissionRun[SampleRun],
    'empty_beam': EmptyBeamRun,
}
"""The run of esssans that each file of I(Q) sets."""


def esssans_workflow(
    values: Mapping[str, Any],
    mask_files: Sequence[Path] = (),
    can: Path | None = None,
) -> sciline.Pipeline:
    """
    LoKI's workflow of esssans for the values of I(Q) that :func:`iofq_values`
    holds, without a direct beam.

    esssans reads the masks from ``mask_files``. Without them, no pixel is masked.
    ``can`` is the file of the background run and of its transmission run; without
    it, the background run is not set.
    """
    workflow = loki.LokiWorkflow()
    for name, run in RUNS.items():
        workflow[Filename[run]] = str(values[name])
    if can is not None:
        workflow[Filename[BackgroundRun]] = str(can)
        workflow[Filename[TransmissionRun[BackgroundRun]]] = str(can)
    workflow[WavelengthBins] = edges_to_variable(values['wavelength'], dim='wavelength')
    workflow[QBins] = edges_to_variable(values['q'], dim='Q')
    workflow[CorrectForGravity] = values['corrections'].gravity
    workflow[UncertaintyBroadcastMode] = UncertaintyBroadcastMode[
        values['corrections'].uncertainties
    ]
    workflow[ReturnEvents] = False
    workflow[DirectBeam] = None
    if mask_files:
        workflow[PixelMaskFilenames] = [str(path) for path in mask_files]
    else:  # esssans would read the masks for the detector of the sample run
        workflow[DetectorMasks] = {}
    centre = values['beam_centre']
    workflow[BeamCenter] = sc.vector([centre.x, centre.y, centre.z], unit='m')
    return workflow


def pytest_configure(config: pytest.Config) -> None:
    # Registered here, where it is used, so that a run of the tests of several
    # packages from the root of the repository knows the marker too.
    config.addinivalue_line(
        'markers',
        "real_data: the test downloads esssans' test data and runs real "
        'reductions; CI leaves it out',
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """
    Mark each test that takes a fixture of :data:`REAL_DATA`, directly or
    through another fixture, as ``real_data``. A test that fetches the test
    data by other code carries the mark itself.

    CI leaves these tests out (``-m "not real_data"``): they download the
    test data and run real reductions, which together hold more memory than a
    hosted runner has.
    """
    for item in items:
        if REAL_DATA & set(getattr(item, 'fixturenames', ())):
            item.add_marker(pytest.mark.real_data)


@pytest.fixture(scope='session')
def coda_file() -> Path:
    """A raw file of LoKI with all nine banks: noise, about 1e4 events per bank."""
    return Path(data.loki_coda_file())


@pytest.fixture(scope='session')
def coda_detector(coda_file: Path) -> DetectorImage:
    """The detector of the coda file, as ``CALIBRATED_DETECTOR`` returns it."""
    return bindings.detector_binding.compute(
        CalibratedDetectorParams(run=coda_file)
    ).detector


@pytest.fixture(scope='session')
def can_file(coda_file: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """
    The coda file as run 2, with only the events of its first three pulses in each
    bank, so that the I(Q) of the coda file as sample minus this file as can is
    not 0.
    """
    path = tmp_path_factory.mktemp('can') / 'can.hdf'
    copy_run(coda_file, path, pulses=3, run='2')
    return path


@pytest.fixture(scope='session')
def beam_file(
    coda_file: Path,
    coda_detector: DetectorImage,
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """
    The coda file as run 3, with every event of the rear bank on a pixel within
    3 cm of :data:`BEAM`. These pixels are outside the masks of :func:`mask_file`.
    """
    bank = coda_detector.banks[BEAM_CENTRE_BANK]
    position = bank.coords['position']
    near = (
        np.hypot(position.fields.x.values - BEAM[0], position.fields.y.values - BEAM[1])
        < 0.03
    )
    numbers = bank.coords['detector_number'].values[near]
    path = tmp_path_factory.mktemp('beam') / 'beam.hdf'
    copy_run(coda_file, path, pulses=5, run='3')
    with h5py.File(path, 'r+') as f:
        ids = f[f'entry/instrument/{BEAM_CENTRE_BANK}/data/event_id']
        ids[...] = np.random.default_rng(seed=1).choice(numbers, size=ids.size)
    return path


@pytest.fixture(scope='session')
def mask_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Masks of the first ten tubes of bank 0 and the last layer of bank 1."""
    path = tmp_path_factory.mktemp('masks') / 'masks.nxs'
    write_pixel_masks(
        path,
        {
            'loki_detector_0': {
                'beamstop': sc.array(dims=['tube'], values=np.arange(56) < 10)
            },
            'loki_detector_1': {
                'broken': sc.array(dims=['layer'], values=[False, False, False, True])
            },
        },
        instrument='LOKI',
    )
    return path


@pytest.fixture(scope='session')
def direct_beam_curves() -> dict[str, sc.DataArray]:
    """Direct-beam functions of banks 0 and 1, over the wavelength bins of I(Q)."""
    edges = sc.linspace(
        'wavelength',
        WAVELENGTH.start,
        WAVELENGTH.stop,
        WAVELENGTH.num_bins + 1,
        unit='angstrom',
    )
    curve = sc.linspace('wavelength', 0.5, 1.5, WAVELENGTH.num_bins)
    return {
        bank: sc.DataArray(curve * scale, coords={'wavelength': edges})
        for bank, scale in (('loki_detector_0', 1.0), ('loki_detector_1', 3.0))
    }


@pytest.fixture(scope='session')
def direct_beam(
    direct_beam_curves: dict[str, sc.DataArray],
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """A direct-beam file of the curves of :func:`direct_beam_curves`."""
    path = tmp_path_factory.mktemp('direct-beam') / 'direct-beam.h5'
    sc.DataGroup(direct_beam_curves).save_hdf5(path)
    return path


@pytest.fixture(scope='session')
def beam_centre() -> BeamCentre:
    """A beam centre typed in: on the rear bank, off the axis."""
    return BeamCentre(x=0.01, y=-0.02, z=5.0)


@pytest.fixture(scope='session')
def iofq_values(coda_file: Path, beam_centre: BeamCentre) -> dict[str, object]:
    """
    The values of I(Q) of the coda file, without a background, other than its
    masks, direct beam and banks.
    """
    return {
        'run': coda_file,
        'transmission': coda_file,
        'empty_beam': coda_file,
        'beam_centre': beam_centre,
        'wavelength': WAVELENGTH,
        'q': QEdges(start=0.01, stop=0.3, num_bins=100),
        'corrections': Corrections(gravity=True, uncertainties='upper_bound'),
        'background': None,
    }


@pytest.fixture
def files(
    coda_file: Path,
    can_file: Path,
    beam_file: Path,
    mask_file: Path,
    direct_beam: Path,
) -> FolderFiles:
    """
    The coda file as run 1, a sample, the can file as run 2, the can, and the beam
    file as run 3, with the masks and the direct beam. Run 1 also serves as a
    transmission run and the empty beam: the role of a raw file only narrows what
    a form offers.
    """
    return FolderFiles(
        coda_file.parent,
        [
            {'file': str(coda_file), 'run': 1, 'role': 'sample'},
            {'file': str(can_file), 'run': 2, 'role': 'background'},
            {'file': str(beam_file), 'run': 3},
            {'file': str(mask_file), 'kind': 'mask'},
            {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
        ],
    )
