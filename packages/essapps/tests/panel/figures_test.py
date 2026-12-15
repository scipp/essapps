# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""What a person sees of each kind of view, drawn with plopp."""

import numpy as np
import pytest
import scipp as sc
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from ess.apps.panel.figures import figure
from ess.apps.plotting import Curve, Curves, Image, Images, Marker, Values


def curve(scale: float = 1.0) -> sc.DataArray:
    q = sc.linspace('Q', 0.01, 1.0, num=6, unit='1/angstrom')
    return sc.DataArray(scale * sc.arange('Q', 1.0, 6.0, unit='1/cm'), coords={'Q': q})


def image(unit: str = 'counts') -> sc.DataArray:
    return sc.DataArray(
        sc.array(dims=['y', 'x'], values=np.arange(1.0, 13.0).reshape(3, 4), unit=unit),
        coords={
            'x': sc.linspace('x', -0.2, 0.2, num=5, unit='m'),
            'y': sc.linspace('y', -0.15, 0.15, num=4, unit='m'),
        },
    )


def plots(drawn: Figure) -> list[Axes]:
    """The axes of the data, without those of the colour bars."""
    return [axes for axes in drawn.axes if axes.get_xlabel()]


def lines(axes: Axes) -> list[Line2D]:
    """The lines shown, without those of masks, which these curves lack."""
    return [line for line in axes.lines if line.get_visible()]


def labels(axes: Axes) -> list[str]:
    legend = axes.get_legend()
    return [] if legend is None else [text.get_text() for text in legend.get_texts()]


def crosses(axes: Axes) -> list[tuple[float, float, str]]:
    return [
        (line.get_xdata()[0], line.get_ydata()[0], line.get_color())
        for line in axes.lines
        if line.get_marker() == '+'
    ]


def test_a_curve_is_one_line_on_the_scales_stated_labelled_by_its_quantity() -> None:
    drawn = figure(Curve(curve(), quantity='I(Q)', xscale='log', yscale='log')).fig

    (axes,) = drawn.axes
    assert (axes.get_xscale(), axes.get_yscale()) == ('log', 'log')
    assert axes.get_ylabel() == 'I(Q) [1/cm]'
    assert axes.get_xlabel() == 'Q [1/Å]'
    assert axes.get_legend() is None
    assert len(lines(axes)) == 1


def test_a_curve_has_linear_axes_by_default_and_a_dimensionless_quantity_no_unit() -> (
    None
):
    drawn = figure(Curve(curve() / curve(), quantity='Transmission')).fig

    (axes,) = drawn.axes
    assert (axes.get_xscale(), axes.get_yscale()) == ('linear', 'linear')
    assert axes.get_ylabel() == 'Transmission'


def test_curves_are_a_line_per_label_in_one_figure_named_in_a_legend() -> None:
    drawn = figure(
        Curves(
            {'3-5 Å': curve(), '5-7 Å': curve(2.0), '7-9 Å': curve(3.0)},
            quantity='I(Q)',
            yscale='log',
        )
    ).fig

    (axes,) = drawn.axes
    assert len(lines(axes)) == 3
    assert labels(axes) == ['3-5 Å', '5-7 Å', '7-9 Å']
    assert (axes.get_xscale(), axes.get_yscale()) == ('linear', 'log')
    assert axes.get_ylabel() == 'I(Q) [1/cm]'


def test_an_image_has_its_quantity_on_the_colour_bar_on_the_scale_stated() -> None:
    drawn = figure(Image(image(), quantity='Counts', scale='log')).fig

    (axes,) = plots(drawn)
    (colorbar,) = (a for a in drawn.axes if a is not axes)
    assert colorbar.get_ylabel() == 'Counts [counts]'
    assert colorbar.get_yscale() == 'log'
    assert (axes.get_xlabel(), axes.get_ylabel()) == ('x [m]', 'y [m]')
    assert crosses(axes) == []
    assert axes.get_legend() is None


def test_an_image_has_a_linear_colour_scale_by_default() -> None:
    drawn = figure(Image(image(), quantity='Counts')).fig

    assert drawn.axes[-1].get_yscale() == 'linear'


def test_an_image_has_one_scale_on_both_axes_if_they_have_one_unit() -> None:
    by_time = image().assign_coords(y=sc.linspace('y', 0.0, 3.0, num=4, unit='s'))

    (same,) = plots(figure(Image(image(), quantity='Counts')).fig)
    (other,) = plots(figure(Image(by_time, quantity='Counts')).fig)

    assert (same.get_aspect(), other.get_aspect()) == (1.0, 'auto')


def test_a_marker_is_a_cross_in_the_units_of_the_image_named_in_a_legend() -> None:
    centre = Marker(sc.scalar(50.0, unit='mm'), sc.scalar(-0.1, unit='m'), 'Centre')

    drawn = figure(Image(image(), quantity='Counts', markers=[centre])).fig

    (axes,) = plots(drawn)
    ((x, y, _),) = crosses(axes)
    assert (x, y) == pytest.approx((0.05, -0.1))
    assert labels(axes) == ['Centre']


def test_images_are_tiled_three_in_a_row_each_titled_by_its_label() -> None:
    banks = {f'bank {i}': Image(image(), quantity='Counts') for i in range(5)}

    drawn = figure(Images(banks)).fig

    tiles = plots(drawn)
    assert [axes.get_title() for axes in tiles] == list(banks)
    places = [axes.get_subplotspec() for axes in tiles]
    assert [(p.rowspan.start, p.colspan.start) for p in places] == [
        (0, 0),
        (0, 1),
        (0, 2),
        (1, 0),
        (1, 1),
    ]


def test_a_marker_label_has_one_colour_in_all_images() -> None:
    def at(x: float, label: str) -> Marker:
        return Marker(sc.scalar(x, unit='m'), sc.scalar(0.0, unit='m'), label)

    drawn = figure(
        Images(
            {
                'front': Image(image(), 'Counts', markers=[at(0.0, 'a'), at(0.1, 'b')]),
                'rear': Image(image(), 'Counts', markers=[at(0.1, 'b')]),
            }
        )
    ).fig

    front, rear = plots(drawn)
    (_, _, a), (_, _, b) = crosses(front)
    assert a != b
    assert [color for _, _, color in crosses(rear)] == [b]
    assert labels(rear) == ['b']


@pytest.mark.parametrize(
    'shown',
    [
        Curve(curve(), quantity='I(Q)'),
        Curves({'a': curve()}, quantity='I(Q)'),
        Image(image(), quantity='Counts'),
        Images({'a': Image(image(), quantity='Counts')}),
    ],
)
def test_a_notebook_shows_the_figure_of_each_kind_as_an_image(
    shown: Curve | Curves | Image | Images,
) -> None:
    assert 'image/svg+xml' in figure(shown)._repr_mimebundle_()


@pytest.mark.parametrize(
    ('shown', 'message'),
    [
        (Curve(image(), quantity='Counts'), 'only 1-D curves'),
        (Curves({}, quantity='Counts'), 'no curves'),
        (Image(curve(), quantity='Counts'), 'only a 2-D image'),
        (Images({}), 'no images'),
    ],
)
def test_a_kind_that_cannot_be_drawn_raises(
    shown: Curve | Curves | Image | Images, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        figure(shown)


def test_values_have_no_figure() -> None:
    with pytest.raises(TypeError, match='Values have no figure'):
        figure(Values({'Sample': 'water'}))
