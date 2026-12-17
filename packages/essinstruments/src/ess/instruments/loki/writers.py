# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The writers of LoKI's outputs, by spec name, for the application
(:data:`.app.LOKI`). It needs the extra ``[loki]``.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ess.sans.io import save_background_subtracted_iofq
from ess.sans.types import Measurement, SampleRun

from ess.apps.writers import DatasetMetadata, Writer

from .specs import COMBINED_IOFQ, IOFQ, SUBTRACT


def _nxcansas(
    outputs: Mapping[str, Any], metadata: DatasetMetadata, directory: Path
) -> None:
    iofq = outputs['iofq']
    # NXcanSAS requires a run. A file without one gets an empty one.
    # scippneutron's run_number_maybe_int raises TypeError on None
    # (scipp/scippneutron#747).
    run = '' if iofq.run is None else iofq.run
    save_background_subtracted_iofq(
        iofq=iofq.intensity,
        out_filename=directory / 'iofq.h5',
        measurement=Measurement[SampleRun](title=iofq.title, run_number=run),
    )


NXCANSAS = Writer(
    name='nxcansas',
    title='NXcanSAS',
    description='I(Q) as iofq.h5, an NXcanSAS file with the title and run of the '
    'run whose I(Q) it is. Of combined runs, it states the title of the first and '
    "every run, such as '60337, 60339'. The file does not state the run of a "
    'background subtracted from it.',
    outputs=('iofq',),
    write=_nxcansas,
)

WRITERS = {spec.name: [NXCANSAS] for spec in (IOFQ, COMBINED_IOFQ, SUBTRACT)}
