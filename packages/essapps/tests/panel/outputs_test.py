# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
``CURVE`` outputs a group with a 1-D and a 0-D array, a 2-D array in a group
with a description, the settings it used, and an optional group it never
returns. It waits for ``gate``, so a test holds its record pending, and a
scale of 0 fails it. ``SCALE`` reads the curve. ``CUBE`` outputs a group with
a 4-D array, whose value tells its position, and a 1-D array, and a 3-D array.
"""

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import panel as pn
import pytest
import scipp as sc
from pydantic import BaseModel, ConfigDict, Field

from ess.apps import Client, Listing, Record, Status, local, plotting
from ess.apps.folder import open_folder
from ess.apps.panel import App, Outputs, Records
from ess.apps.panel.records import describe
from ess.apps.testing import FakeFiles, RecordingClient, read_file
from ess.spec import (
    FileRef,
    Referenced,
    RunFile,
    WorkflowSpec,
    function_binding,
)


class Settings(BaseModel):
    scale: float = 1.0


class Curve(BaseModel):
    """
    Counts per bin, and their total.

    The total is that of every bin.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    counts: sc.DataArray
    total: sc.Variable
    bins: int


class Image(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    counts: sc.Variable


class Total(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    value: sc.Variable


class CurveParams(BaseModel):
    run: RunFile
    settings: Settings = Field(default_factory=Settings)


class CurveOutputs(BaseModel):
    curve: Curve
    image: Image = Field(description='Counts per pixel.')
    used: Settings
    extra: Image | None = None


class Cube(BaseModel):
    """Counts by time, layer, y, and x, and by x only."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    counts: sc.DataArray
    profile: sc.DataArray


class CubeParams(BaseModel):
    settings: Settings = Field(default_factory=Settings)


class CubeOutputs(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    cube: Cube
    volume: sc.DataArray


class ScaleParams(BaseModel):
    curve: Referenced[Curve]


class ScaleOutputs(BaseModel):
    total: Total


class FrameParams(BaseModel):
    picture: Referenced[Image]


CURVE = WorkflowSpec(
    name='curve',
    version=1,
    title='Curve',
    description='The counts of a run.',
    params=CurveParams,
    outputs=CurveOutputs,
)
SCALE = WorkflowSpec(
    name='scale',
    version=1,
    title='Scale',
    description='The total of a curve.',
    params=ScaleParams,
    outputs=ScaleOutputs,
)


FRAME = WorkflowSpec(
    name='frame',
    version=1,
    title='Frame',
    description='The total of an image.',
    params=FrameParams,
    outputs=ScaleOutputs,
)


CUBE = WorkflowSpec(
    name='cube',
    version=1,
    title='Cube',
    description='A cube of counts that tells its position.',
    params=CubeParams,
    outputs=CubeOutputs,
)

CUBE_SIZES = {'time': 4, 'layer': 3, 'y': 5, 'x': 6}


def position(**steps: int) -> float:
    """The value of the cube at the given indices, 0 for a dimension left out."""
    place = {'time': 1000, 'layer': 100, 'y': 10, 'x': 1}
    return float(sum(place[dim] * i for dim, i in steps.items()))


def cube(params: CubeParams) -> CubeOutputs:
    grid = np.indices(list(CUBE_SIZES.values()))
    values = sum(g * position(**{d: 1}) for g, d in zip(grid, CUBE_SIZES, strict=True))
    counts = sc.DataArray(
        sc.array(dims=list(CUBE_SIZES), values=values, unit='counts'),
        coords={d: sc.arange(d, float(n)) for d, n in CUBE_SIZES.items()},
    )
    return CubeOutputs(
        cube=Cube(counts=counts, profile=counts['time', 0]['layer', 0]['y', 0].copy()),
        volume=counts['time', 0].copy(),
    )


@pytest.fixture
def gate() -> threading.Event:
    opened = threading.Event()
    opened.set()
    return opened


@pytest.fixture
def run(tmp_path: Path) -> tuple[FakeFiles, FileRef]:
    files = FakeFiles('p1', tmp_path)
    return files, files.measure(101, {'counts': [1.0, 2.0, 3.0]})


@pytest.fixture
def client(run: tuple[FakeFiles, FileRef], gate: threading.Event) -> Iterator[Client]:
    def curve(params: CurveParams) -> CurveOutputs:
        gate.wait()
        counts = sc.array(dims=['x'], values=read_file(params.run)['counts'])
        counts *= 1 / params.settings.scale
        return CurveOutputs(
            curve=Curve(
                counts=sc.DataArray(counts, coords={'x': sc.arange('x', 3.0)}),
                total=counts.sum(),
                bins=3,
            ),
            image=Image(counts=sc.ones(dims=['y', 'x'], shape=[2, 3], unit='counts')),
            used=params.settings,
        )

    def scale(params: ScaleParams) -> ScaleOutputs:
        return ScaleOutputs(total=Total(value=params.curve.total))

    def frame(params: FrameParams) -> ScaleOutputs:
        return ScaleOutputs(total=Total(value=params.picture.counts.sum()))

    bind = [
        function_binding(CURVE, curve),
        function_binding(SCALE, scale),
        function_binding(FRAME, frame),
        function_binding(CUBE, cube),
    ]
    with local(proposal='p1', files=run[0], bind=bind) as client:
        yield client


@pytest.fixture
def file(run: tuple[FakeFiles, FileRef]) -> FileRef:
    return run[1]


def outputs_of(client: Client, *records: Record) -> Outputs:
    client.wait(list(records))
    return Outputs(client, Listing(client))


def rows(outputs: Outputs) -> list[tuple[str, str, str]]:
    table = outputs.table.widget.value
    return list(zip(table['Type'], table['Output'], table['Status'], strict=True))


def at(record: Record) -> str:
    """The time of a label: the local time the record was created."""
    return f'{record.created.astimezone():%H:%M}'


def test_an_output_is_listed_by_its_type_and_time_newest_first(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    outputs = outputs_of(client, curve, scale)

    assert rows(outputs) == [
        ('Total', f'Total ({at(scale)})', 'completed'),
        ('Curve', f'Curve ({at(curve)})', 'completed'),
        ('Image', f'Image ({at(curve)}, image)', 'completed'),
        ('Settings', f'Settings ({at(curve)})', 'completed'),
    ]  # not extra, an Image too, which the workflow did not return
    assert outputs.table.widget.groupby == ['Type']
    outputs.panel()  # builds, with the warnings of Panel as errors


def test_outputs_of_one_type_and_time_are_told_apart_by_their_record(
    client: Client, file: FileRef
) -> None:
    first = client.submit(CURVE, params={'run': file})
    second = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, first, second)

    curves = [label for tp, label, _ in rows(outputs) if tp == 'Curve']
    if at(first) == at(second):
        assert curves == [
            f'Curve ({at(second)}, curve, {second.id[:6]})',
            f'Curve ({at(first)}, curve, {first.id[:6]})',
        ]
    assert len(set(curves)) == 2


def test_the_output_selected_shows_what_it_is_and_its_value(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, curve)

    outputs.select(curve, 'curve')
    detail = outputs.detail.object
    assert detail.startswith(f'### Curve ({at(curve)}): completed')
    assert 'Counts per bin, and their total.' in detail
    assert 'The total is' not in detail  # only the first paragraph
    assert f'**Record** Curve ({at(curve)})' in detail
    assert '- counts: array (x: 3) [dimensionless], coordinates x' in detail
    assert '- total: 6' in detail
    assert '- bins: 3' in detail

    outputs.select(curve, 'image')
    assert 'Counts per pixel.' in outputs.detail.object


def test_the_plot_has_a_figure_per_array_of_one_or_two_dimensions(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, curve)

    outputs.select(curve, 'curve')
    figures = outputs.view.objects
    assert len(figures) == 1  # not the 0-D total
    assert isinstance(figures[0], pn.pane.Matplotlib)

    outputs.select(curve, 'image')
    assert isinstance(outputs.view.objects[0], pn.pane.Matplotlib)


def test_an_output_without_an_array_is_shown_but_not_plotted(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file, 'settings': {'scale': 2.0}})
    outputs = outputs_of(client, curve)
    outputs.select(curve, 'used')

    assert '- scale: 2' in outputs.detail.object
    assert outputs.view.objects == []


def test_a_failed_record_lists_its_outputs_as_failed(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file, 'settings': {'scale': 0.0}})
    outputs = outputs_of(client, curve)
    outputs.select(curve, 'curve')

    assert [s for _, _, s in rows(outputs)] == ['failed'] * 4
    assert '**Failure** ZeroDivisionError' in outputs.detail.object
    assert '**Value**' not in outputs.detail.object
    assert outputs.view.objects == []


def test_the_provenance_graph_shows_each_record_read_and_their_files(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    outputs = outputs_of(client, curve, scale)
    outputs.select(scale, 'total')
    outputs.views.value = 'Provenance'

    graph = outputs.graph
    assert graph.nodes == [file, curve, scale]
    assert graph.edges == [(curve, scale, 'curve'), (file, curve, 'run')]
    assert outputs.view.objects  # the graph, with the node picked below it
    listing = Listing(client)
    assert graph.detail.object == describe(client, listing, scale)
    graph.pick(curve)
    assert graph.detail.object == describe(client, listing, curve)
    graph.pick(file)
    assert graph.detail.object.startswith('### run 101')
    outputs.panel()  # builds, with the warnings of Panel as errors


def test_a_refresh_draws_the_graph_again_and_keeps_the_node_picked(
    client: Client, file: FileRef, gate: threading.Event
) -> None:
    gate.clear()
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    outputs = Outputs(client, Listing(client))
    outputs.views.value = 'Provenance'
    outputs.select(scale, 'total')
    outputs.graph.pick(curve)
    assert ': pending' in outputs.graph.detail.object

    gate.set()
    client.wait([curve, scale])
    outputs.refresh(Listing(client))
    assert outputs.graph.detail.object.startswith(f'### Curve ({at(curve)}): completed')


def test_removing_an_output_releases_its_record_and_stops_listing_it(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, curve)
    outputs.select(curve, 'image')
    outputs.remove()

    assert rows(outputs) == []
    assert outputs.selected is None
    assert client.readable(curve) == ()
    assert client.records() == [curve]  # the record stays


def test_removing_a_pending_output_cancels_its_record(
    client: Client, file: FileRef, gate: threading.Event
) -> None:
    gate.clear()
    curve = client.submit(CURVE, params={'run': file})
    outputs = Outputs(client, Listing(client))
    outputs.select(curve, 'curve')
    outputs.remove()
    gate.set()

    assert client.wait(curve) is Status.CANCELLED
    assert rows(outputs) == []


def test_removing_a_failed_output_stops_listing_it(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file, 'settings': {'scale': 0.0}})
    outputs = outputs_of(client, curve)
    outputs.select(curve, 'curve')
    outputs.remove()

    assert rows(outputs) == []


def test_a_refresh_keeps_the_plot_while_new_records_come_before_it(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, curve)
    outputs.select(curve, 'image')
    plot = outputs.view.objects[0]

    newer = client.submit(SCALE, params={'curve': curve.ref('curve')})
    client.wait(newer)
    outputs.refresh(Listing(client))
    assert outputs.selected == (curve, 'image')
    assert outputs.view.objects == [plot]


def test_the_app_lists_a_record_pending_until_a_poll_after_it_finished(
    client: Client, file: FileRef, gate: threading.Event
) -> None:
    gate.clear()
    app = App(client)
    app.form.set({'run': file}, Listing(app.client))

    record = app.submit()
    assert record is not None
    label = app.refresh().labels[record.id]
    assert app.message.object == f'Submitted {label}.'
    assert app.refresh().pending == [record]
    app.outputs.select(record, 'curve')
    assert ': pending' in app.outputs.detail.object

    gate.set()
    client.wait(record)
    app.poll()
    assert app.message.object == f'Computed {label}.'
    assert app.outputs.selected == (record, 'curve')
    assert '**Value**' in app.outputs.detail.object


def test_the_records_list_each_record_with_what_its_request_names(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    client.wait([curve, scale])
    listing = Listing(client)
    records = Records(client, listing)

    table = records.table.widget.value
    assert table['Record'].tolist() == [f'Scale ({at(scale)})', f'Curve ({at(curve)})']
    assert table['Reads'].tolist() == [f'Curve ({at(curve)})', 'run 101']
    records.select(curve)
    detail = records.detail.object
    assert detail == describe(client, listing, curve)
    assert '**Spec** Curve (`curve/v1`): The counts of a run.' in detail
    assert '**Reads** run 101' in detail
    assert '"scale": 1.0' in detail
    records.panel()  # builds, with the warnings of Panel as errors


def test_the_summary_of_an_output_reads_no_value(client: Client, file: FileRef) -> None:
    curve = client.submit(CURVE, params={'run': file})
    client.wait(curve)
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]

    outputs.select(curve, 'used')  # nothing to plot
    assert recording.outputs == []
    outputs.select(curve, 'curve')

    assert recording.described == [(curve.id, 'used'), (curve.id, 'curve')]
    assert '- counts: array (x: 3)' in outputs.detail.object
    assert recording.outputs == [(curve.id, 'curve', None)]  # the plot only


def test_an_output_released_since_it_was_listed_is_shown_as_not_readable(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    outputs = outputs_of(client, curve)
    client.release(curve)

    outputs.select(curve, 'curve')

    assert '**Value** not readable' in outputs.detail.object
    assert outputs.view.objects == []
    outputs.views.value = 'Provenance'
    assert outputs.view.objects  # the graph still shows


def sliders(outputs: Outputs) -> list[pn.widgets.IntSlider]:
    columns = [v for v in outputs.view.objects if isinstance(v, pn.Column)]
    return [
        o for c in columns for o in c.objects if isinstance(o, pn.widgets.IntSlider)
    ]


def cut(outputs: Outputs, n: int = 0) -> Any:
    """The figure drawn in the nth view with sliders: its title and colour range."""
    column = [v for v in outputs.view.objects if isinstance(v, pn.Column)][n]
    fig = column.objects[-1].object
    return fig.axes[0].get_title(), fig.axes[1].get_ylim()


def drag(slider: pn.widgets.IntSlider, index: int) -> None:
    """
    Drag a slider to ``index`` without releasing it. The event takes the path
    of one from the browser: assigning ``value`` in Python also sets
    ``value_throttled``, as a release does.
    """
    slider._process_events({'value': index})


def move(slider: pn.widgets.IntSlider, index: int) -> None:
    """Drag a slider to ``index`` and release it."""
    drag(slider, index)
    slider._process_events({'value_throttled': index})


def test_an_array_of_more_than_two_dimensions_has_a_slider_per_other_dimension(
    client: Client,
) -> None:
    record = client.compute(CUBE)
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]

    outputs.select(record, 'cube')

    assert [s.name for s in sliders(outputs)] == ['time', 'layer']
    assert [s.end for s in sliders(outputs)] == [3, 2]
    assert 'array (time: 4, layer: 3, y: 5, x: 6) [counts]' in outputs.detail.object
    title, (low, high) = cut(outputs, 0)
    assert title.endswith('counts (time=0, layer=0)')
    assert (low, high) == (position(), position(y=4, x=5))


def test_the_slider_reads_only_the_cut_it_draws(client: Client) -> None:
    record = client.compute(CUBE)
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]
    outputs.select(record, 'cube')
    time, layer = sliders(outputs)

    drag(time, 3)
    assert len(recording.outputs) == 1  # not until released
    move(time, 3)
    move(layer, 2)

    assert recording.outputs[1:] == [
        (record.id, 'cube', {'time': 3, 'layer': 0}),
        (record.id, 'cube', {'time': 3, 'layer': 2}),
    ]
    assert all(select for _, _, select in recording.outputs)
    title, (low, high) = cut(outputs, 0)
    assert title.endswith('counts (time=3, layer=2)')
    assert (low, high) == (
        position(time=3, layer=2),
        position(time=3, layer=2, y=4, x=5),
    )


def test_a_field_of_one_or_two_dimensions_is_drawn_from_the_first_cut(
    client: Client,
) -> None:
    record = client.compute(CUBE)
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]

    outputs.select(record, 'cube')

    plain, with_sliders = outputs.view.objects
    assert isinstance(plain, pn.pane.Matplotlib)
    assert isinstance(with_sliders, pn.Column)
    assert len(recording.outputs) == 1
    assert recording.outputs[0][2] is not None


@pytest.mark.xfail(
    strict=True,
    reason='Outputs draws a 2-D field that has the dimension of a slider of another '
    'field as the cut at index 0, not whole',
)
def test_a_field_of_two_dimensions_with_the_dimension_of_a_slider_is_drawn_whole(
    run: tuple[FakeFiles, FileRef],
) -> None:
    class Trace(BaseModel, arbitrary_types_allowed=True):
        counts: sc.DataArray  # time, y, x
        trace: sc.DataArray  # time, x

    class TraceOutputs(BaseModel):
        trace: Trace

    trace_spec = WorkflowSpec(
        name='trace',
        version=1,
        title='Trace',
        description='Counts by time, y, and x, and summed over y.',
        params=CubeParams,
        outputs=TraceOutputs,
    )
    counts = sc.DataArray(
        sc.array(dims=['time', 'y', 'x'], values=np.arange(24.0).reshape(2, 3, 4))
    )
    whole = counts.sum('y')
    bind = [
        function_binding(
            trace_spec,
            lambda params: TraceOutputs(trace=Trace(counts=counts, trace=whole)),
        )
    ]
    with local(proposal='p1', files=run[0], bind=bind) as client:
        record = client.compute(trace_spec)
        outputs = Outputs(client, Listing(client))
        outputs.select(record, 'trace')

    plain, _ = outputs.view.objects
    colour_ranges = [axes.get_ylim() for axes in plain.object.axes[1:]]
    assert colour_ranges == [(whole.min().value, whole.max().value)]


def test_an_array_output_has_a_slider_for_each_dimension_but_the_last_two(
    client: Client,
) -> None:
    record = client.compute(CUBE)
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]

    outputs.select(record, 'volume')

    assert [s.name for s in sliders(outputs)] == ['layer']
    move(sliders(outputs)[0], 2)
    assert recording.outputs == [
        (record.id, 'volume', {'layer': 0}),
        (record.id, 'volume', {'layer': 2}),
    ]
    _, (low, _) = cut(outputs, 0)
    assert low == position(layer=2)


def test_a_slider_over_a_released_value_shows_why_it_cannot_draw(
    client: Client,
) -> None:
    record = client.compute(CUBE)
    outputs = outputs_of(client, record)
    outputs.select(record, 'volume')
    client.release(record)

    move(sliders(outputs)[0], 1)

    assert 'not readable' in outputs.view.objects[0].objects[-1].object


class Banks(BaseModel, arbitrary_types_allowed=True):
    """Counts by bank, each with sizes of its own."""

    counts: dict[str, sc.DataArray]


class BanksOutputs(BaseModel):
    banks: Banks


@pytest.fixture
def banks(run: tuple[FakeFiles, FileRef]) -> Iterator[tuple[Client, Record]]:
    """A record whose output holds a 3-D array of 2 layers and one of 3, and a 1-D."""
    spec = WorkflowSpec(
        name='banks',
        version=1,
        title='Banks',
        description='Counts by bank.',
        params=CubeParams,
        outputs=BanksOutputs,
    )

    def counts(layers: int) -> sc.DataArray:
        values = np.arange(layers * 6.0).reshape(layers, 2, 3)
        return sc.DataArray(sc.array(dims=['layer', 'y', 'x'], values=values))

    outputs = BanksOutputs(
        banks=Banks(
            counts={
                'front': counts(2),
                'rear': counts(3),
                'monitor': sc.DataArray(sc.arange('t', 4.0)),
            }
        )
    )
    bind = [function_binding(spec, lambda params: outputs)]
    with local(proposal='p1', files=run[0], bind=bind) as client:
        yield client, client.compute(spec)


def test_a_mapping_of_arrays_is_summarised_and_drawn_by_key(
    banks: tuple[Client, Record],
) -> None:
    client, record = banks
    outputs = Outputs(client, Listing(client))

    outputs.select(record, 'banks')

    assert '- counts:\n  - front: array (layer: 2, y: 2, x: 3)' in outputs.detail.object
    assert '\n  - monitor: array (t: 4)' in outputs.detail.object
    plain = outputs.view.objects[0]
    assert isinstance(plain, pn.pane.Matplotlib)  # the monitor
    assert [s.end for s in sliders(outputs)] == [1, 2]
    assert [cut(outputs, n)[0] for n in range(2)] == [
        f'Banks ({at(record)}) counts front (layer=0)',
        f'Banks ({at(record)}) counts rear (layer=0)',
    ]


def test_the_slider_of_an_array_in_a_mapping_cuts_that_array_only(
    banks: tuple[Client, Record],
) -> None:
    client, record = banks
    recording = RecordingClient(client)
    outputs = Outputs(recording, Listing(client))  # type: ignore[arg-type]
    outputs.select(record, 'banks')

    move(sliders(outputs)[1], 2)  # a layer that the front bank lacks

    title, (low, high) = cut(outputs, 1)
    assert title.endswith('counts rear (layer=2)')
    assert (low, high) == (12.0, 17.0)
    # The selection of a read slices every array with the dimension, so the
    # arrays of a mapping are read whole, once.
    assert recording.outputs == [(record.id, 'banks', None)]


class Masks(BaseModel, arbitrary_types_allowed=True):
    """Masks by bank, then by name."""

    masks: dict[str, dict[str, sc.Variable]]


class MasksOutputs(BaseModel):
    masks: Masks


def test_the_arrays_of_a_mapping_of_mappings_are_drawn_by_their_keys(
    run: tuple[FakeFiles, FileRef],
) -> None:
    spec = WorkflowSpec(
        name='masks',
        version=1,
        title='Masks',
        description='Masks by bank.',
        params=CubeParams,
        outputs=MasksOutputs,
    )
    mask = sc.array(dims=['tube'], values=[True, False, True])
    outputs = MasksOutputs(
        masks=Masks(masks={'front': {'beamstop': mask, 'broken': ~mask}, 'rear': {}})
    )
    bind = [function_binding(spec, lambda params: outputs)]
    with local(proposal='p1', files=run[0], bind=bind) as client:
        record = client.compute(spec)
        view = Outputs(client, Listing(client))

        view.select(record, 'masks')

    titles = [pane.object.axes[0].get_title() for pane in view.view.objects]
    assert titles == [
        f'Masks ({at(record)}) masks front beamstop',
        f'Masks ({at(record)}) masks front broken',
    ]


class Seen:
    """The outputs a view was called with, and the curve it returns."""

    def __init__(self) -> None:
        self.outputs: list[CurveOutputs] = []

    def counts(self, out: CurveOutputs) -> plotting.Curve:
        self.outputs.append(out)
        return plotting.Curve(out.curve.counts, quantity='Counts')

    def view(self, title: str = 'Counts') -> plotting.View:
        return plotting.View(title=title, function=self.counts, returns=plotting.Curve)


def explode(out: CurveOutputs) -> plotting.Curve:
    raise RuntimeError('no plot today')


EXPLODE = plotting.View(title='Bad', function=explode, returns=plotting.Curve)


def test_the_views_of_a_spec_are_offered_for_its_records_and_drawn(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    client.wait([curve, scale])
    seen = Seen()
    outputs = Outputs(client, Listing(client), views={CURVE.name: [seen.view()]})
    assert outputs.views.options == ['Plot', 'Provenance']

    outputs.select(curve, 'image')
    assert outputs.views.options == ['Plot', 'Counts', 'Provenance']
    outputs.select(scale, 'total')
    assert outputs.views.options == ['Plot', 'Provenance']
    outputs.select(curve, 'used')
    outputs.views.value = 'Counts'

    (out,) = seen.outputs
    assert out.curve.counts.sizes == {'x': 3}
    assert out.used == Settings()
    assert out.extra is None  # an optional output that was not returned
    (pane,) = outputs.view.objects
    assert isinstance(pane, pn.pane.Matplotlib)
    (axes,) = pane.object.axes
    assert axes.get_ylabel() == 'Counts'


def test_a_view_the_record_does_not_offer_falls_back_to_the_plot(
    client: Client, file: FileRef
) -> None:
    curve = client.submit(CURVE, params={'run': file})
    scale = client.submit(SCALE, params={'curve': curve.ref('curve')})
    client.wait([curve, scale])
    outputs = Outputs(client, Listing(client), views={CURVE.name: [Seen().view()]})
    outputs.select(curve, 'curve')
    outputs.views.value = 'Counts'

    outputs.select(scale, 'total')

    assert outputs.views.value == 'Plot'
    outputs.select(curve, 'curve')  # the pick stays where it is offered
    outputs.views.value = 'Provenance'
    outputs.select(curve, 'image')
    assert outputs.views.value == 'Provenance'


def test_a_view_that_fails_shows_why_as_text(client: Client, file: FileRef) -> None:
    curve = client.submit(CURVE, params={'run': file})
    client.wait(curve)
    outputs = Outputs(client, Listing(client), views={CURVE.name: [EXPLODE]})
    outputs.select(curve, 'curve')

    outputs.views.value = 'Bad'

    (text,) = outputs.view.objects
    assert 'Bad failed' in text.object
    assert 'RuntimeError: no plot today' in text.object


def test_a_values_view_shows_a_row_per_label(client: Client, file: FileRef) -> None:
    def sizes(out: CurveOutputs) -> plotting.Values:
        total = out.curve.total * sc.scalar(1.0, unit='counts')
        return plotting.Values({'Total': total, 'Bins': out.curve.bins})

    curve = client.submit(CURVE, params={'run': file})
    client.wait(curve)
    view = plotting.View(title='Sizes', function=sizes, returns=plotting.Values)
    outputs = Outputs(client, Listing(client), views={CURVE.name: [view]})
    outputs.select(curve, 'curve')

    outputs.views.value = 'Sizes'

    (pane,) = outputs.view.objects
    assert isinstance(pane, pn.pane.DataFrame)
    shown = pane.object
    assert dict(zip(shown.index, shown.iloc[:, 0], strict=True)) == {
        'Total [counts]': '6',
        'Bins': '3',
    }


def shown_values(
    client: Client, file: FileRef, function: Callable[..., plotting.Values]
) -> Any:
    """The pane of a view ``function`` that returns values, of a curve."""
    curve = client.submit(CURVE, params={'run': file})
    client.wait(curve)
    view = plotting.View(title='Values', function=function, returns=plotting.Values)
    outputs = Outputs(client, Listing(client), views={CURVE.name: [view]})
    outputs.select(curve, 'curve')
    outputs.views.value = 'Values'
    (pane,) = outputs.view.objects
    return pane


def test_a_values_view_of_an_array_shows_why_it_fails(
    client: Client, file: FileRef
) -> None:
    pane = shown_values(client, file, plotting.fields('curve'))

    assert pane.object.startswith('Values failed: `TypeError: a DataArray has no')


def test_a_values_view_with_no_values_says_so(client: Client, file: FileRef) -> None:
    pane = shown_values(client, file, plotting.fields('extra'))

    assert pane.object.endswith('has no output to show.')


def test_a_value_of_several_lines_shows_each_line(
    client: Client, file: FileRef
) -> None:
    pane = shown_values(client, file, lambda _: plotting.Values({'Files': 'a\nb'}))

    assert pane.object.iloc[0, 0] == 'a<br>b'


def picture(out: ScaleOutputs, *, picture: Image) -> plotting.Image:
    total = picture.counts.sum().value
    return plotting.Image(sc.DataArray(picture.counts), quantity=f'Sum {total}')


@pytest.fixture
def frame_view(client: Client, file: FileRef) -> tuple[Outputs, Record, Record]:
    """The outputs with a view of a frame that draws the image it referenced."""
    curve = client.submit(CURVE, params={'run': file})
    frame = client.submit(FRAME, params={'picture': curve.ref('image')})
    client.wait([curve, frame])
    view = plotting.View(
        title='Picture', function=picture, returns=plotting.Image, inputs=('picture',)
    )
    return Outputs(client, Listing(client), views={FRAME.name: [view]}), curve, frame


def test_a_view_takes_the_value_its_record_referenced(
    client: Client, frame_view: tuple[Outputs, Record, Record]
) -> None:
    outputs, curve, frame = frame_view
    outputs.select(frame, 'total')

    outputs.views.value = 'Picture'

    (pane,) = outputs.view.objects
    assert isinstance(pane, pn.pane.Matplotlib), pane.object
    total = client.output(curve, 'image').counts.sum().value
    _, colorbar = pane.object.axes
    assert colorbar.get_ylabel() == f'Sum {total} [counts]'


def test_a_view_whose_input_is_released_says_what_to_do(
    client: Client, frame_view: tuple[Outputs, Record, Record]
) -> None:
    outputs, curve, frame = frame_view
    client.release(curve)
    outputs.select(frame, 'total')

    outputs.views.value = 'Picture'

    (text,) = outputs.view.objects
    assert 'Picture failed' in text.object
    assert 'NotReadable: picture is no longer available' in text.object
    assert 'Compute it again' in text.object


def test_a_view_cannot_take_the_title_of_a_view_of_every_record() -> None:
    views = {CURVE.name: [Seen().view('Plot')]}
    with pytest.raises(ValueError, match="curve: \\['Plot'\\]"):
        Outputs(None, None, views=views)  # type: ignore[arg-type]


def test_the_views_of_a_spec_are_offered_for_every_version_bound(
    run: tuple[FakeFiles, FileRef],
) -> None:
    newer = CUBE.model_copy(update={'version': 2})
    bind = [function_binding(CUBE, cube), function_binding(newer, cube)]
    with local(proposal='p1', files=run[0], bind=bind) as client:
        old, new = client.compute(CUBE), client.compute(newer)
        outputs = Outputs(client, Listing(client), views={CUBE.name: [EXPLODE]})

        for record in (old, new):
            outputs.select(record, 'volume')
            assert outputs.views.options == ['Plot', 'Bad', 'Provenance']


class Block(BaseModel):
    """``CubeOutputs`` after ``volume`` was renamed, under the same version."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    cube: Cube
    block: sc.DataArray


def block(params: CubeParams) -> Block:
    outputs = cube(params)
    return Block(cube=outputs.cube, block=outputs.volume)


@pytest.fixture
def stored_cube(tmp_path: Path) -> Iterator[tuple[Client, Record]]:
    """
    A client of a folder with a persisted record of ``CUBE``, opened again with
    other outputs bound under the same version: a record of an unbound spec.
    """
    (tmp_path / 'files.csv').write_text('file,run\n')
    with open_folder(tmp_path, [function_binding(CUBE, cube)]) as client:
        record = client.compute(CUBE, persist=True)
    renamed = WorkflowSpec(**{**dict(CUBE), 'outputs': Block})
    with open_folder(tmp_path, [function_binding(renamed, block)]) as client:
        yield client, record


def test_a_record_of_an_unbound_spec_lists_its_outputs_by_name(
    stored_cube: tuple[Client, Record],
) -> None:
    client, record = stored_cube
    listing = Listing(client)
    outputs = Outputs(client, listing, views={CUBE.name: [EXPLODE]})

    spec = '**Spec** `cube/v1`, an unbound spec'
    assert spec in describe(client, listing, record)
    assert rows(outputs) == [
        ('cube', f'cube ({at(record)})', 'completed'),
        ('volume', f'volume ({at(record)})', 'completed'),
    ]
    outputs.select(record, 'cube')
    assert outputs.views.options == ['Plot', 'Provenance']  # no view of the spec
    outputs.panel()  # builds, with the warnings of Panel as errors


def test_a_group_of_a_record_of_an_unbound_spec_is_drawn_from_the_stored_data(
    stored_cube: tuple[Client, Record],
) -> None:
    client, record = stored_cube
    outputs = Outputs(client, Listing(client))

    outputs.select(record, 'cube')

    assert outputs.detail.object.startswith(f'### cube ({at(record)}): completed')
    assert 'array (time: 4, layer: 3, y: 5, x: 6) [counts]' in outputs.detail.object
    plain, with_sliders = outputs.view.objects
    assert isinstance(plain, pn.pane.Matplotlib)  # the profile
    assert isinstance(with_sliders, pn.Column)  # the counts
    move(sliders(outputs)[0], 3)
    title, (low, _) = cut(outputs, 0)
    assert title.endswith('counts (time=3, layer=0)')
    assert low == position(time=3)


def test_an_array_of_a_record_of_an_unbound_spec_is_drawn_from_the_stored_data(
    stored_cube: tuple[Client, Record],
) -> None:
    client, record = stored_cube
    outputs = Outputs(client, Listing(client))

    outputs.select(record, 'volume')

    assert '- volume: array (layer: 3, y: 5, x: 6) [counts]' in outputs.detail.object
    move(sliders(outputs)[0], 2)
    _, (low, _) = cut(outputs, 0)
    assert low == position(layer=2)


def test_the_app_passes_its_views_to_the_outputs(client: Client, file: FileRef) -> None:
    curve = client.submit(CURVE, params={'run': file})
    client.wait(curve)
    seen = Seen()
    app = App(client, views={CURVE.name: [seen.view()]})
    app.poll()

    app.outputs.select(curve, 'curve')
    app.outputs.views.value = 'Counts'

    assert len(seen.outputs) == 1
