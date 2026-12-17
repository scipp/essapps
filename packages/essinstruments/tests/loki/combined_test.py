# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Combined I(Q) through :class:`~ess.batch.Intake`, as a person makes it: the runs,
I(Q) of each, verdicts, combined I(Q) of the good runs of each sequence, and the
can subtracted.
"""

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import scipp as sc
from ess.batch import Batch, BatchManager, FolderDefinitions, Intake, left_to_reduce
from ess.batch.web import Pages
from ess.batch.web.models import NewBatch
from ess.instruments.loki.batch import SOURCES, STAGED
from ess.instruments.loki.bindings import (
    BINDINGS,
    run_summary_binding,
    subtract_binding,
)
from ess.instruments.loki.specs import (
    COMBINED_IOFQ,
    IOFQ,
    RUN_SUMMARY,
    SUBTRACT,
    BeamCentre,
    CombinedIofQParams,
    IofQ,
    IofQOutputs,
    IofQParams,
)

from ess.apps import Client, FolderFiles, file
from ess.apps.folder import open_folder
from ess.spec import function_binding

Q = sc.linspace('Q', 0.01, 0.3, 4, unit='1/angstrom')


def fake_iofq(params: IofQParams | CombinedIofQParams) -> IofQOutputs:
    """An I(Q) of ones whose run names the stem of each file read."""
    runs = params.run if isinstance(params.run, list) else [params.run]
    ones = sc.ones(sizes={'Q': 3}, with_variances=True)
    return IofQOutputs(
        iofq=IofQ(
            intensity=sc.DataArray(ones, coords={'Q': Q}),
            title=None,
            run=', '.join(Path(run).stem for run in runs),
        ),
        transmission_fraction=sc.DataArray(sc.ones(sizes={'wavelength': 2})),
    )


FAKE = [
    run_summary_binding,
    function_binding(IOFQ, fake_iofq),
    function_binding(COMBINED_IOFQ, fake_iofq),
    subtract_binding,
]


@dataclass
class Chain:
    intake: Intake
    runs: Batch
    iofq: Batch

    def combine(self) -> Batch:
        """
        The batch of combined I(Q), made by "New batch" on the page of I(Q),
        with its settings.
        """
        made = Pages(self.intake).create(
            NewBatch(
                title='Combined I(Q)',
                spec=COMBINED_IOFQ.name,
                source='combined',
                upstream={'runs': self.runs.label, 'iofq': self.iofq.label},
                settings_from=self.iofq.label,
            )
        )
        return self.intake.manager.batch(made.label)

    def subtract(self, iofq: Batch) -> Batch:
        return self.intake.create(
            SUBTRACT.name,
            title='Subtracted',
            source='subtracted',
            upstream={'runs': self.runs.label, 'iofq': iofq.label},
        )


def chain(
    client: Client,
    folder: Path,
    settings: Mapping[str, Any],
    staged: Collection[str] = (),
) -> Chain:
    """The runs, and I(Q) of each sample and can with ``settings``."""
    manager = BatchManager(client, definitions=FolderDefinitions(folder), staged=staged)
    intake = Intake(manager, sources=SOURCES)
    runs = intake.create(RUN_SUMMARY.name, title='Runs', source='runs')
    iofq = intake.create(
        IOFQ.name,
        title='I(Q)',
        source='measured-runs',
        upstream={'runs': runs.label},
        settings=settings,
    )
    return Chain(intake, runs, iofq)


def reduced(batch: Batch) -> None:
    records = batch.reduce(left_to_reduce(batch.state()))
    batch.client.wait(list(records.values()))


def judge(batch: Batch, verdicts: Mapping[str, str | None]) -> None:
    """Set the verdict of each row of ``verdicts``, as a person does on the page."""
    table = batch.table()
    for key, verdict in verdicts.items():
        table.loc[key, 'verdict'] = verdict
    batch.set_table(table)


def results(batch: Batch) -> dict[str, Any]:
    """The output ``iofq`` of the result of each row of ``batch``, by key."""
    client = batch.client
    return {
        r.member: client.output(r, 'iofq') for r in client.records(label=batch.label)
    }


def register(folder: Path, *runs: Mapping[str, Any]) -> FolderFiles:
    """An empty file per run of ``runs``, each the metadata of its run."""
    (folder / 'raw').mkdir()
    for run in runs:
        (folder / 'raw' / f'{run["run"]}.nxs').touch()
    return FolderFiles(
        folder,
        [{'file': f'raw/{run["run"]}.nxs', 'kind': 'raw'} | dict(run) for run in runs],
    )


@pytest.fixture
def toy(tmp_path: Path) -> Iterator[Chain]:
    """
    Fake I(Q) of the can 70001 and the water runs 70004 to 70006, which are a
    sequence. Only 70005 states the can.
    """
    files = register(
        tmp_path,
        {'run': 70001, 'role': 'background', 'sample': 'can'},
        {'run': 70002, 'role': 'transmission', 'sample': 'can'},
        {'run': 70003, 'role': 'transmission', 'sample': 'water'},
        {'run': 70004, 'role': 'sample', 'sample': 'water'},
        {'run': 70005, 'role': 'sample', 'sample': 'water', 'sequence': 70004}
        | {'can': 70001},
        {'run': 70006, 'role': 'sample', 'sample': 'water', 'sequence': 70004},
    )
    settings = {
        'empty_beam': file(run=70003),
        'direct_beam': None,
        'beam_centre': {'x': 0.0, 'y': 0.0, 'z': 5.0},
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 3},
    }
    with open_folder(tmp_path, FAKE, files=files) as client:
        yield chain(client, tmp_path, settings)


GOOD_BUT_70005 = {'70001': 'good', '70004': 'good', '70005': 'bad', '70006': 'good'}


def test_the_good_runs_of_a_sequence_are_combined_and_the_can_subtracted(
    toy: Chain,
) -> None:
    reduced(toy.iofq)
    judge(toy.iofq, GOOD_BUT_70005)

    combined = toy.combine()
    reduced(combined)
    subtracted = toy.subtract(combined)
    reduced(subtracted)

    assert {key: iofq.run for key, iofq in results(combined).items()} == {
        '70001': '70001',
        '70004': '70004, 70006',
    }
    ((key, iofq),) = results(subtracted).items()
    assert (key, iofq.run, iofq.background_run) == ('70004', '70004, 70006', '70001')
    assert combined.settings == toy.iofq.settings


def test_a_changed_verdict_lists_the_row_of_its_sequence_to_replace(
    toy: Chain,
) -> None:
    reduced(toy.iofq)
    judge(toy.iofq, GOOD_BUT_70005)
    combined = toy.combine()

    judge(toy.iofq, {'70005': 'good'})
    changed = toy.intake.changed_rows(combined.label)
    toy.intake.add_rows(combined.label, ['70004'], replace=True)

    assert list(changed.index) == ['70004']
    runs = toy.runs.table()['run']
    assert combined.table().at['70004', 'run'] == [
        runs[key] for key in ('70004', '70005', '70006')
    ]
    assert combined.table().at['70001', 'run'] == [runs['70001']]


@pytest.mark.parametrize('verdict', ['bad', None])
def test_a_combined_row_of_which_no_run_is_good_any_more_is_listed_incomplete(
    toy: Chain, verdict: str | None
) -> None:
    reduced(toy.iofq)
    judge(toy.iofq, GOOD_BUT_70005)
    combined = toy.combine()
    reduced(combined)

    judge(toy.iofq, dict.fromkeys(['70004', '70005', '70006'], verdict))
    changed = toy.intake.changed_rows(combined.label)

    assert list(changed.index) == ['70004']
    assert changed.at['70004', 'incomplete']
    with pytest.raises(ValueError, match='incomplete'):
        toy.intake.add_rows(combined.label, ['70004'], replace=True)


def test_verdicts_stay_when_the_rows_of_iofq_are_replaced(toy: Chain) -> None:
    judge(toy.iofq, {'70004': 'good', '70005': 'bad'})
    table = toy.runs.table()
    table.loc['70005', 'role'] = 'background'
    toy.runs.set_table(table)

    changed = toy.intake.changed_rows(toy.iofq.label)
    toy.intake.add_rows(toy.iofq.label, list(toy.iofq.table().index), replace=True)

    assert list(changed.index) == ['70005']
    verdicts = toy.iofq.table()['verdict']
    assert verdicts.dropna().to_dict() == {'70004': 'good', '70005': 'bad'}
    assert toy.iofq.table().at['70005', 'role'] == 'background'


def test_a_batch_of_iofq_per_run_gives_each_run_of_a_sequence_the_can_of_one(
    toy: Chain,
) -> None:
    reduced(toy.iofq)

    subtracted = toy.subtract(toy.iofq)
    reduced(subtracted)

    assert {key: q.background_run for key, q in results(subtracted).items()} == {
        '70004': '70001',
        '70005': '70001',
        '70006': '70001',
    }


def test_the_halves_of_a_run_combined_with_real_data_are_subtracted(
    tmp_path: Path,
    coda_file: Path,
    can_file: Path,
    beam_file: Path,
    halves: list[Path],
    direct_beam: Path,
    beam_centre: BeamCentre,
) -> None:
    listed = [
        {'file': str(coda_file), 'run': 1, 'role': 'transmission', 'sample': 'water'},
        {'file': str(can_file), 'run': 2, 'role': 'background', 'sample': 'can'},
        {'file': str(beam_file), 'run': 3, 'role': 'transmission', 'sample': 'can'},
        {'file': str(halves[0]), 'run': 4, 'role': 'sample', 'sample': 'water'}
        | {'can': 2},
        {'file': str(halves[1]), 'run': 5, 'role': 'sample', 'sample': 'water'}
        | {'sequence': 4},
        {'file': str(direct_beam), 'kind': 'calibration', 'role': 'direct_beam'},
    ]
    settings = {
        'empty_beam': file(run=1),
        'direct_beam': file(path=direct_beam),
        'beam_centre': beam_centre.model_dump(),
        'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
        'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
        'banks': ['loki_detector_0', 'loki_detector_1'],
    }
    files = FolderFiles(coda_file.parent, listed)
    with open_folder(tmp_path, BINDINGS, files=files) as client:
        real = chain(client, tmp_path, settings, staged=STAGED)
        reduced(real.iofq)
        judge(real.iofq, {'2': 'good', '4': 'good', '5': 'good'})
        combined = real.combine()
        reduced(combined)
        subtracted = real.subtract(combined)
        reduced(subtracted)

        assert {key: q.run for key, q in results(combined).items()} == {
            '2': '2',
            '4': '4, 5',
        }
        ((key, iofq),) = results(subtracted).items()
        assert (key, iofq.run, iofq.background_run) == ('4', '4, 5', '2')
        assert iofq.intensity.sizes == {'Q': 100}
