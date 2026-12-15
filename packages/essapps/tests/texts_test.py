# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Plain values as text."""

import scipp as sc

from ess.apps.texts import column, text


def test_a_value_is_text_with_the_unit_of_a_variable() -> None:
    assert text(sc.scalar(5000.0, unit='mm')) == '5000 mm'
    assert text(sc.scalar(2.5)) == '2.5'
    assert text(0.1 + 0.2) == '0.3'
    assert text(0.123456789, digits=None) == '0.123456789'
    assert text(123456789) == '123456789'
    assert text(None) == ''


def test_a_time_is_text_in_utc_without_trailing_zeros() -> None:
    whole = sc.datetime('2026-11-16T07:00:47', unit='ns')
    fraction = sc.datetime('2026-11-16T07:00:47.950', unit='ms')

    assert text(whole) == '2026-11-16 07:00:47 UTC'
    assert text(fraction) == '2026-11-16 07:00:47.95 UTC'


def test_values_in_one_unit_show_it_in_the_label() -> None:
    values = [sc.scalar(5.0, unit='m'), None]

    assert column('Position', values) == ('Position [m]', ['5', ''])


def test_values_in_several_units_show_each_its_unit() -> None:
    values = [sc.scalar(5.0, unit='m'), sc.scalar(8.0, unit='mm'), None]

    assert column('Position', values) == ('Position', ['5 m', '8 mm', ''])
