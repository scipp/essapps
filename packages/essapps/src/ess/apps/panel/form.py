# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A form for a pydantic model of params: the fields of :mod:`ess.apps.fields`, shown.

This module places widgets and connects their events. What a field holds, and
what is missing, is in :mod:`ess.apps.fields`.

The form has a tab per parameter, with the tabs on the left, as in esslivedata's
dashboard (scipp/esslivedata#1426). The same widgets serve a parameter, a field
of a group at any depth, and an element of a list.

The option of nothing in a picker has the value ``UNSET``, not ``None``. Panel
does not send ``None`` to the browser when it first shows a picker, so the
picker would show no option at all.

A table is a ``Tabulator``, so a notebook loads Panel with
``pn.extension('tabulator')``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

import pandas as pd
import panel as pn
from pydantic import BaseModel

from ess.apps import Listing
from ess.apps.fields import (
    UNSET,
    ChoiceField,
    Field,
    Fields,
    FileField,
    GroupField,
    Input,
    InputsField,
    MultiSelectField,
    NothingField,
    RowsField,
    ScalarField,
)


def _bound(
    field: Field,
    widget: Any,
    show: Callable[[], None],
    written: Callable[[Any], None],
    name: str = 'value',
) -> None:
    """
    Runs ``show`` now and on each change of ``field``.

    Passes to ``written`` each value a person sets at ``name`` of ``widget``. Changes
    that ``show`` makes are not passed. This includes a value that Panel replaces
    because the new options lack it.
    """
    showing = False

    def shown() -> None:
        nonlocal showing
        showing = True
        try:
            show()
        finally:
            showing = False

    def changed(event: Any) -> None:
        if not showing:
            written(event.new)

    shown()
    field.subscribe(shown)
    widget.param.watch(changed, name)


def _input_widget(field: Input) -> Any:
    options: dict[str, Any] = {'label': field.label, 'sizing_mode': 'stretch_width'}
    if not isinstance(field, ScalarField):
        return pn.widgets.Select(**options)
    options['description'] = field.description
    if field.kind == 'float':
        return pn.widgets.FloatInput(**options)
    if field.kind == 'int':
        return pn.widgets.IntInput(**options)
    if field.kind == 'text':
        return pn.widgets.TextInput(**options)
    if field.kind == 'time':
        return pn.widgets.DatetimePicker(**options)
    return pn.widgets.Select(**options)


def _input(field: Input) -> Any:
    widget = _input_widget(field)
    options: list[tuple[str, Any]] = []

    def show() -> None:
        nonlocal options
        if list(field.options.items()) != options:
            options = list(field.options.items())
            widget.options = dict(field.options)
        widget.label = field.label
        widget.value = field.value

    def written(value: Any) -> None:
        field.value = value

    _bound(field, widget, show, written)
    return widget


def _inputs(field: InputsField) -> Any:
    column = pn.Column(sizing_mode='stretch_width')
    shown: dict[Input, Any] = {}

    def show() -> None:
        nonlocal shown
        shown = {e: shown[e] if e in shown else _input(e) for e in field.elements}
        objects = list(shown.values())
        if column.objects != objects:
            column.objects = objects

    show()
    field.subscribe(show)
    add = pn.widgets.Button(label=f'Add to {field.label}')
    add.on_click(lambda _: field.add())
    remove = pn.widgets.Button(label=f'Remove from {field.label}')
    remove.on_click(lambda _: field.remove())
    return pn.Column(column, pn.Row(add, remove))


def _multiselect(field: MultiSelectField) -> Any:
    """A box per option. An unset list shows as an empty one."""
    # A CheckBoxGroup shows neither its label nor a description, so the row
    # above it does.
    heading = [pn.pane.Markdown(field.label)]
    if field.description:
        heading.append(pn.widgets.TooltipIcon(value=field.description))
    widget = pn.widgets.CheckBoxGroup(
        label=field.label, options=field.options, inline=True
    )

    def show() -> None:
        widget.value = [] if field.value is UNSET else field.value

    def written(value: list[Any]) -> None:
        field.value = value

    _bound(field, widget, show, written)
    return pn.Column(pn.Row(*heading), widget, sizing_mode='stretch_width')


def _group(field: GroupField) -> Any:
    return pn.Column(
        *(
            _view(f)
            if isinstance(f, ScalarField | InputsField | MultiSelectField | FileField)
            else pn.Card(
                _view(f),
                title=field.titles[name],
                collapsible=False,
                sizing_mode='stretch_width',
            )
            for name, f in field.fields.items()
        ),
        sizing_mode='stretch_width',
    )


def _choice(field: ChoiceField) -> Any:
    selector = pn.widgets.RadioBoxGroup(options=field.offered, inline=True)
    views = {label: _view(a) for label, a in field.alternatives.items()}

    def show() -> None:
        selector.value = field.chosen
        selector.visible = field.selector_visible
        for label, view in views.items():
            view.visible = label == field.chosen

    def written(label: str | None) -> None:
        field.chosen = label

    _bound(field, selector, show, written)
    return pn.Column(selector, *views.values(), sizing_mode='stretch_width')


def _rows(field: RowsField) -> Any:
    table = pn.widgets.Tabulator(
        disabled=True,
        selectable=True,
        sortable=False,
        show_index=False,
        layout='fit_columns',
        sizing_mode='stretch_width',
    )
    message = pn.pane.Markdown()
    add = pn.widgets.Button(label='Add as new row')
    add.on_click(lambda _: field.add_row())
    update = pn.widgets.Button(label='Update row', disabled=True)
    update.on_click(lambda _: field.update_row())
    remove = pn.widgets.Button(label='Remove')
    remove.on_click(lambda _: field.remove_rows())
    discard = pn.widgets.Button(label='Discard')
    discard.on_click(lambda _: field.discard())
    columns: dict[str, list[str]] | None = None

    def show() -> None:
        nonlocal columns
        if columns is not field.columns:
            columns = field.columns
            # Of text, since Tabulator formats a column by its type when first
            # shown, and a column without rows would be one of numbers.
            table.value = pd.DataFrame(columns, dtype=str)
        table.selection = field.selection
        update.disabled = not field.can_update
        message.object = field.message

    _bound(field, table, show, field.select, 'selection')
    return pn.Column(
        table,
        _view(field.editor),
        pn.Row(add, update, remove, discard),
        message,
        sizing_mode='stretch_width',
    )


def _view(field: Field) -> Any:
    """The widgets of ``field``, kept up to date with it."""
    if isinstance(field, Input):
        return _input(field)
    if isinstance(field, InputsField):
        return _inputs(field)
    if isinstance(field, MultiSelectField):
        return _multiselect(field)
    if isinstance(field, GroupField):
        return _group(field)
    if isinstance(field, ChoiceField):
        return _choice(field)
    if isinstance(field, RowsField):
        return _rows(field)
    if isinstance(field, NothingField):
        return pn.Spacer(height=0)
    raise TypeError(f'no widget for {type(field).__name__}')


class Form(Fields):
    """The :class:`~ess.apps.fields.Fields` of a pydantic model, shown as tabs."""

    def __init__(
        self,
        model: type[BaseModel],
        listing: Listing,
        *,
        fields: Collection[str] | None = None,
        title: str = '',
        description: str = '',
    ) -> None:
        super().__init__(model, listing, fields=fields, title=title)
        heading = f'**{title}**: {description}' if title else description
        self._panel = pn.Column(
            pn.pane.Markdown(heading),
            pn.Tabs(
                *(
                    pn.Column(
                        _view(field),
                        name=self.titles[name],
                        sizing_mode='stretch_width',
                    )
                    for name, field in self.fields.items()
                ),
                tabs_location='left',
                sizing_mode='stretch_width',
                max_width=800,
            ),
            sizing_mode='stretch_width',
        )

    def panel(self) -> Any:
        return self._panel
