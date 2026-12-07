# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The application through its widgets, in the order a person uses it: detector,
masks, beam centre, an angle mask around it, I(Q) of a can and of a sample, and
the sample minus the can.
"""

import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import panel as pn
import pytest
from ess.batch import plots
from ess.batch.plots import Shown
from ess.instruments.loki.app import LOKI
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.specs import (
    BEAM_CENTRE,
    CALIBRATED_DETECTOR,
    CREATE_MASK,
    IOFQ,
    MASKS,
    SUBTRACT,
)
from ess.instruments.loki.views import VIEWS

from ess.apps import Client, FolderFiles, Listing, Record, file, local
from ess.apps.panel import App
from ess.apps.plotting import View, evaluate
from ess.spec import WorkflowSpec

pn.extension('tabulator')

TWO_BANKS = ['loki_detector_0', 'loki_detector_1']


@dataclass
class Session:
    app: App
    detector: Record
    masks: Record
    centre: Record
    angles: Record
    can: Record
    sample: Record
    subtracted: Record


@pytest.fixture
def session(
    files: FolderFiles, mask_file: Path, direct_beam: Path
) -> Iterator[Session]:
    """The app with every step, up to I(Q) of a sample minus a can, computed."""
    with local(proposal='p1', files=files, bind=BINDINGS) as client:
        app = App(client, views=VIEWS)

        def submit(title: str, params: dict[str, Any]) -> Record:
            app.picker.value = title
            app.form.set(params, Listing(app.client))
            record = app.submit()
            assert record is not None
            client.wait(record)
            app.poll()
            return record

        # Run 3 counts a beam on the rear bank.
        detector = submit('Calibrated detector', {'run': file(run=3)})
        image = detector.ref('detector')
        masks = submit(
            'Pixel masks',
            {'detector': image, 'mask_files': [file(path=mask_file)]},
        )
        centre = submit('Beam centre', {'detector': image, 'masks': masks.ref('masks')})
        angles = submit(
            'Create mask',
            {
                'detector': image,
                'beam_centre': centre.ref('centre'),
                'base': masks.ref('masks'),
                'shapes': [{'start': 0.0, 'stop': 0.2}],
            },
        )
        settings = {
            'empty_beam': file(run=1),
            'direct_beam': file(path=direct_beam),
            'masks': angles.ref('masks'),
            'beam_centre': centre.ref('centre'),
            'wavelength': {'start': 3.0, 'stop': 10.0, 'num_bins': 35},
            'q': {'start': 0.01, 'stop': 0.3, 'num_bins': 100},
            'banks': TWO_BANKS,
        }
        can = submit(
            'I(Q)', {**settings, 'run': file(run=2), 'transmission': file(run=2)}
        )
        # The sample in wavelength bands as well, the can without.
        sample = submit(
            'I(Q)',
            {
                **settings,
                'run': file(run=1),
                'transmission': file(run=1),
                'wavelength_bands': 4,
            },
        )
        subtracted = submit(
            'Subtract background',
            {'sample': sample.ref('iofq'), 'background': can.ref('iofq')},
        )
        yield Session(app, detector, masks, centre, angles, can, sample, subtracted)


def test_masks_then_centre_then_angles_then_a_can_and_a_sample_are_computed(
    session: Session,
) -> None:
    client = session.app.client

    for record in (
        session.detector,
        session.masks,
        session.centre,
        session.angles,
        session.can,
        session.sample,
        session.subtracted,
    ):
        assert client.failure(record) is None
    assert session.angles.request.params['beam_centre'] == session.centre.ref('centre')
    assert session.sample.request.params['beam_centre'] == session.centre.ref('centre')
    assert session.sample.request.params['masks'] == session.angles.ref('masks')
    assert session.sample.request.params['banks'] == TWO_BANKS
    assert session.subtracted.request.params == {
        'sample': session.sample.ref('iofq'),
        'background': session.can.ref('iofq'),
    }


def by_title(figure: Any) -> dict[str, Any]:
    """The axes of a figure that have a title, by title."""
    return {axes.get_title(): axes for axes in figure.axes if axes.get_title()}


def counts(axes: Any) -> float:
    """The sum of the counts that an image shows, without the masked pixels."""
    return float(np.nansum(axes.images[0].get_array()))


def test_the_views_of_loki_in_the_app_draw_the_outputs_of_real_records(
    session: Session,
) -> None:
    outputs = session.app.outputs
    drawn = {}
    for record, name, view in [
        (session.detector, 'detector', 'Detector image'),
        (session.masks, 'masks', 'Masks on image'),
        (session.centre, 'centre', 'Centre on image'),
        (session.angles, 'masks', 'Masks on image'),
        (session.sample, 'iofq', 'I(Q)'),
        (session.sample, 'iofq', 'I(Q) by band'),
        (session.sample, 'transmission_fraction', 'Transmission'),
        (session.subtracted, 'iofq', 'I(Q)'),
    ]:
        outputs.select(record, name)
        outputs.views.value = view
        (pane,) = outputs.view.objects
        assert isinstance(pane, pn.pane.Matplotlib), pane.object
        drawn[record.id, view] = pane.object

    def of_bank(record: Record, view: str, bank: str) -> float:
        return counts(by_title(drawn[record.id, view])[bank])

    image = by_title(drawn[session.detector.id, 'Detector image'])
    assert list(image) == [f'loki_detector_{i}' for i in range(9)]
    # The mask file masks a layer of bank 1; the beam is outside its masks of bank 0.
    bank1 = 'loki_detector_1'
    detector_counts = of_bank(session.detector, 'Detector image', bank1)
    assert 0 < of_bank(session.masks, 'Masks on image', bank1) < detector_counts
    rear = 'loki_detector_0'
    file_masks = of_bank(session.masks, 'Masks on image', rear)
    assert 0 < of_bank(session.angles, 'Masks on image', rear) < file_masks
    (centre,) = (
        a for a in drawn[session.centre.id, 'Centre on image'].axes if a.images
    )
    assert counts(centre) == file_masks
    (cross,) = (line for line in centre.lines if line.get_marker() == '+')
    found = session.app.client.output(session.centre, 'centre')
    assert (cross.get_xdata()[0], cross.get_ydata()[0]) == (found.x, found.y)
    (legend,) = centre.get_legend().get_texts()
    assert legend.get_text().startswith('Centre: x = ')
    for record in (session.sample, session.subtracted):
        (iofq,) = drawn[record.id, 'I(Q)'].axes
        assert (iofq.get_xscale(), iofq.get_yscale()) == ('log', 'log')
        assert iofq.get_ylabel() == 'I(Q)'  # dimensionless
    (bands,) = drawn[session.sample.id, 'I(Q) by band'].axes
    assert [t.get_text() for t in bands.get_legend().get_texts()] == [
        '3-4.8 Å',
        '4.8-6.6 Å',
        '6.6-8.2 Å',
        '8.2-10 Å',
    ]
    (transmission,) = drawn[session.sample.id, 'Transmission'].axes
    assert transmission.get_ylabel() == 'Transmission'
    assert transmission.get_yscale() == 'linear'
    assert transmission.get_legend() is None  # the one curve of the run


def figures(
    view: View, spec: WorkflowSpec[Any, Any], record: Record, client: Client
) -> list[dict[str, Any]]:
    """The figures of ``view`` of ``record`` on the batch page."""
    value = evaluate(view, client, record, spec.outputs)
    figures, _ = plots.drawn([Shown('k', 'row', 0, False, value)])
    return figures


def test_the_views_of_the_batch_page_of_loki_draw_the_outputs_of_real_records(
    session: Session,
) -> None:
    client = session.app.client

    def shown(spec: WorkflowSpec[Any, Any], record: Record) -> dict[str, Any]:
        """The figure of each view of ``spec`` of ``record``, by title."""
        return {
            view.title: figures(view, spec, record, client)[0]
            for view in LOKI.views[spec.name]
        }

    sample, subtracted, centre = (
        shown(IOFQ, session.sample),
        shown(SUBTRACT, session.subtracted),
        shown(BEAM_CENTRE, session.centre),
    )

    assert list(sample) == ['I(Q)', 'I(Q) by band', 'Transmission']
    assert list(subtracted) == ['I(Q)']
    iofq = client.output(session.sample, 'iofq').intensity
    (curve,) = sample['I(Q)']['data']
    assert np.allclose(np.array(curve['y'], dtype=float), iofq.values, equal_nan=True)
    bands = client.output(session.sample, 'iofq_bands')
    by_band = sample['I(Q) by band']['data']
    # 35 bins from 3 to 10 Å as 9, 9, 8 and 9 bins
    assert [c['name'] for c in by_band] == [
        '3-4.8 Å',
        '4.8-6.6 Å',
        '6.6-8.2 Å',
        '8.2-10 Å',
    ]
    for band, c in enumerate(by_band):
        y = np.array(c['y'], dtype=float)
        assert np.allclose(y, bands['band', band].values, equal_nan=True)
    assert sample['Transmission']['layout']['xaxis']['title']['text'] == (
        'wavelength [Å]'
    )
    scales = {
        title: (figure['layout']['xaxis']['type'], figure['layout']['yaxis']['type'])
        for title, figure in sample.items()
    }
    assert scales == {
        'I(Q)': ('log', 'log'),
        'I(Q) by band': ('log', 'log'),
        'Transmission': ('linear', 'linear'),
    }
    image, cross = centre['Centre on image']['data']
    found = client.output(session.centre, 'centre')
    assert (cross['x'], cross['y']) == ([found.x], [found.y])
    rear = 'loki_detector_0'
    detector = client.output(session.detector, 'detector').banks[rear]
    masks = client.output(session.masks, 'masks').masks[rear]
    # every pixel of the bank on the image, without the masked ones
    counts = np.array(image['customdata'], dtype=float)
    assert np.nansum(counts) == pytest.approx(detector.assign_masks(masks).sum().value)


def test_the_detector_views_of_the_batch_page_of_loki_draw_an_image_per_bank(
    session: Session,
) -> None:
    client = session.app.client

    def by_bank(
        spec: WorkflowSpec[Any, Any], record: Record, title: str
    ) -> dict[str, Any]:
        """The heatmap of each bank in the only view of ``spec``, called ``title``."""
        (view,) = LOKI.views[spec.name]
        assert view.title == title
        return {
            figure['layout']['meta']['label']: figure['data'][0]
            for figure in figures(view, spec, record, client)
        }

    def counts(image: dict[str, Any]) -> float:
        return float(np.nansum(np.array(image['customdata'], dtype=float)))

    def blank(image: dict[str, Any]) -> int:
        return sum(value is None for row in image['z'] for value in row)

    detector = by_bank(CALIBRATED_DETECTOR, session.detector, 'Detector image')
    masks = by_bank(MASKS, session.masks, 'Masks on image')
    angles = by_bank(CREATE_MASK, session.angles, 'Masks on image')

    banks = client.output(session.detector, 'detector').banks
    assert list(detector) == list(masks) == list(angles) == list(banks)
    assert len(banks) == 9
    file_masks = client.output(session.masks, 'masks').masks
    for bank, pixels in banks.items():
        assert counts(detector[bank]) == pytest.approx(pixels.sum().value)
        unmasked = pixels.assign_masks(file_masks[bank]).sum().value
        assert counts(masks[bank]) == pytest.approx(unmasked)
    # The mask file masks a layer of bank 1; the angle mask adds pixels of bank 0.
    bank1, rear = 'loki_detector_1', 'loki_detector_0'
    assert blank(masks[bank1]) > blank(detector[bank1])
    assert counts(masks[bank1]) < counts(detector[bank1])
    assert blank(angles[rear]) > blank(masks[rear])
    assert counts(angles[rear]) < counts(masks[rear])


def test_the_view_by_band_of_an_iofq_without_bands_says_so(session: Session) -> None:
    (view,) = (v for v in LOKI.views[IOFQ.name] if v.title == 'I(Q) by band')
    with pytest.raises(ValueError, match='reduced without wavelength bands'):
        evaluate(view, session.app.client, session.can, IOFQ.outputs)


def test_the_batch_application_of_loki_needs_no_plot_library() -> None:
    code = (
        'import sys; import ess.instruments.loki.app;'
        "assert 'plopp' not in sys.modules"
    )
    subprocess.run(  # noqa: S603
        [sys.executable, '-I', '-c', code], check=True
    )
