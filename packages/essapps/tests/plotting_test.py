# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""What an application decides about plots, without a widget library."""

import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import scipp as sc
from pydantic import BaseModel, Field

from ess.apps import Client, NotReadable, Record, Request, SpecId, local
from ess.apps.folder import open_folder
from ess.apps.plotting import Curve, Curves, Values, View, evaluate, fields, slider_dims
from ess.apps.testing import FakeFiles, RecordingClient
from ess.spec import OutputRef, Referenced, WorkflowSpec, function_binding
from ess.spec.scipp_types import ScalarVariable


class Counts(BaseModel, arbitrary_types_allowed=True):
    counts: sc.DataArray


class MeasureParams(BaseModel):
    height: float = 1.0


class MeasureOutputs(BaseModel):
    measured: Counts


class ScaleParams(BaseModel):
    measured: Referenced[Counts]
    factor: float = 2.0


class ScaleOutputs(BaseModel, arbitrary_types_allowed=True):
    scaled: sc.DataArray
    total: sc.Variable
    clipped: sc.DataArray | None = None


class Run(BaseModel, arbitrary_types_allowed=True):
    start: ScalarVariable = Field(title='Start time')
    sample: str
    position: ScalarVariable = Field(title='Carriage position')


class Export(BaseModel):
    files: list[str] = Field(title='Files')
    count: int


class InfoOutputs(BaseModel):
    info: Run


MEASURE = WorkflowSpec(
    name='measure',
    version=1,
    title='Measure',
    description='Counts of one height.',
    params=MeasureParams,
    outputs=MeasureOutputs,
)
SCALE = WorkflowSpec(
    name='scale',
    version=1,
    title='Scale',
    description='The counts measured times a factor.',
    params=ScaleParams,
    outputs=ScaleOutputs,
)


INFO = WorkflowSpec(
    name='info',
    version=1,
    title='Info',
    description='What the file says about a run.',
    params=MeasureParams,
    outputs=InfoOutputs,
)


def info(params: MeasureParams) -> InfoOutputs:
    start = sc.datetime('2026-11-30T10:02:11', unit='s')
    position = sc.scalar(params.height, unit='m')
    return InfoOutputs(info=Run(start=start, sample='water', position=position))


def measure(params: MeasureParams) -> MeasureOutputs:
    counts = sc.DataArray(
        sc.array(dims=['x'], values=[params.height] * 3),
        coords={'x': sc.arange('x', 3.0)},
    )
    return MeasureOutputs(measured=Counts(counts=counts))


def scale(params: ScaleParams) -> ScaleOutputs:
    scaled = params.measured.counts * params.factor
    return ScaleOutputs(scaled=scaled, total=scaled.data.sum())


@pytest.fixture
def client(tmp_path: Path) -> Iterator[Client]:
    bind = [
        function_binding(MEASURE, measure),
        function_binding(SCALE, scale),
        function_binding(INFO, info),
    ]
    with local(proposal='p', files=FakeFiles('p', tmp_path), bind=bind) as client:
        yield client


@pytest.fixture
def scaled(client: Client) -> Record:
    measured = client.submit(MEASURE, params={'height': 2.0})
    record = client.submit(
        SCALE, params={'measured': measured.ref('measured'), 'factor': 3.0}
    )
    client.wait([measured, record])
    return record


def scaled_and_measured(
    outputs: ScaleOutputs, *, measured: Counts, factor: float
) -> Curves:
    return Curves(
        {'scaled': outputs.scaled, f'measured times {factor}': measured.counts},
        quantity='Counts',
    )


def test_a_view_gets_the_outputs_a_referenced_output_and_a_plain_param(
    client: Client, scaled: Record
) -> None:
    view = View(
        title='Both',
        function=scaled_and_measured,
        returns=Curves,
        inputs=('measured', 'factor'),
    )

    shown = evaluate(view, client, scaled, ScaleOutputs)

    assert isinstance(shown, Curves)
    assert list(shown.curves) == ['scaled', 'measured times 3.0']
    assert shown.curves['scaled'].values.tolist() == [6.0] * 3
    assert shown.curves['measured times 3.0'].values.tolist() == [2.0] * 3


def test_a_view_that_returns_another_kind_than_it_states_raises(
    client: Client, scaled: Record
) -> None:
    def scaled_curves(outputs: ScaleOutputs) -> Curves:
        return Curves({'scaled': outputs.scaled}, quantity='Counts')

    view = View(title='Scaled', function=scaled_curves, returns=Curve)

    with pytest.raises(
        TypeError, match='the view Scaled returned a Curves, not a Curve'
    ):
        evaluate(view, client, scaled, ScaleOutputs)


def test_a_view_reads_each_output_it_accesses_once_and_no_other(
    client: Client, scaled: Record
) -> None:
    def scaled_twice(outputs: ScaleOutputs) -> Curves:
        return Curves({'a': outputs.scaled, 'b': outputs.scaled}, quantity='Counts')

    recording = RecordingClient(client)
    view = View(title='Twice', function=scaled_twice, returns=Curves)

    evaluate(view, recording, scaled, ScaleOutputs)  # type: ignore[arg-type]

    assert recording.outputs == [(scaled.id, 'scaled', None)]


def test_an_output_the_record_lacks_is_none_and_one_the_spec_lacks_raises(
    client: Client, scaled: Record
) -> None:
    clipped = []

    def missing(outputs: ScaleOutputs) -> Curve:
        clipped.append(outputs.clipped)
        return Curve(outputs.nothing, quantity='Counts')  # type: ignore[attr-defined]

    view = View(title='Missing', function=missing, returns=Curve)

    with pytest.raises(AttributeError, match="has no output 'nothing'"):
        evaluate(view, client, scaled, ScaleOutputs)
    assert clipped == [None]


def test_a_view_of_a_cleared_record_raises_not_readable(
    client: Client, scaled: Record
) -> None:
    client.clear([scaled])
    view = View(
        title='Scaled',
        function=lambda outputs: Curve(outputs.scaled, quantity='Counts'),
        returns=Curve,
    )

    with pytest.raises(NotReadable):
        evaluate(view, client, scaled, ScaleOutputs)


def test_every_dimension_but_the_last_two_has_a_slider() -> None:
    assert slider_dims({'time': 50, 'layer': 20, 'y': 200, 'x': 200}) == [
        'time',
        'layer',
    ]
    assert slider_dims({'layer': 2, 'y': 3, 'x': 4}) == ['layer']
    assert slider_dims({'y': 3, 'x': 4}) == []
    assert slider_dims({'x': 4}) == []
    assert slider_dims({}) == []


def test_fields_labels_the_fields_of_a_group_output_by_their_titles(
    client: Client,
) -> None:
    record = client.submit(INFO, params={'height': 5.0})
    client.wait(record)
    view = View(title='Run', function=fields('info'), returns=Values)

    shown = evaluate(view, client, record, InfoOutputs)

    assert shown.texts() == {
        'Start time': '2026-11-30 10:02:11 UTC',
        'sample': 'water',
        'Carriage position [m]': '5',
    }


def test_fields_labels_a_group_output_read_as_stored_by_its_keys(
    tmp_path: Path,
) -> None:
    (tmp_path / 'files.csv').write_text('file\n')
    with open_folder(tmp_path, [function_binding(INFO, info)]) as client:
        client.wait(client.submit(INFO, params={'height': 5.0}, persist=True))
    view = View(title='Run', function=fields('info'), returns=Values)

    with open_folder(tmp_path, []) as client:
        (record,) = client.records()
        shown = evaluate(view, client, record, InfoOutputs)

    assert shown.texts() == {
        'start': '2026-11-30 10:02:11 UTC',
        'sample': 'water',
        'position [m]': '5',
    }


def test_fields_joins_a_list_field_into_a_line_per_item() -> None:
    outputs = SimpleNamespace(export=Export(files=['a.h5', 'b.h5'], count=2))

    shown = fields('export')(outputs)

    assert shown.texts() == {'Files': 'a.h5\nb.h5', 'count': '2'}


def test_a_view_input_cannot_be_an_element_of_an_output() -> None:
    element = OutputRef(record='r', output='images', key='first')
    record = Record(
        id='s',
        request=Request(SpecId(name='s', version=1), params={'image': element}),
        proposal='p',
        submitter='u',
        created=datetime.now(UTC),
        outputs=(),
    )
    view = View(
        title='Image',
        function=lambda outputs, image: Curve(image, quantity='Counts'),
        returns=Curve,
        inputs=('image',),
    )
    with pytest.raises(ValueError, match='image does not reference a whole output'):
        evaluate(view, None, record, ScaleOutputs)  # type: ignore[arg-type]


def test_what_an_application_decides_about_plots_needs_no_panel() -> None:
    code = (
        'import sys; import ess.apps, ess.apps.plotting, ess.apps.listing;'
        "assert 'panel' not in sys.modules and 'plopp' not in sys.modules"
    )
    subprocess.run(  # noqa: S603
        [sys.executable, '-I', '-c', code], check=True
    )
