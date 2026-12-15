"""
The outputs of the proposal's records, listed by type, to plot, to trace, or to
remove.

An output should be a group, so that its type shows what it is, such as
``BeamCentre``. The type of an array shows only ``DataArray``.
"""

from __future__ import annotations

import functools
import html
import inspect
from collections.abc import Callable, Mapping
from typing import Any

import pandas as pd
import panel as pn
import plopp as pp
import scipp as sc
from pydantic.fields import FieldInfo

from ess.apps import ArrayInfo, Client, Listing, NotReadable, Record, Status
from ess.apps.plotting import Values, Views, evaluate, slider_dims
from ess.apps.protocol import Selection
from ess.apps.selection import selected
from ess.apps.texts import text
from ess.spec import field_types

from .figures import Drawn, figure
from .graph import Graph
from .table import Table, with_sidebar

_PLOT = 'Plot'
_PROVENANCE = 'Provenance'

_Path = tuple[str, ...]
"""Where an array is in an output: a field of a group or a key of a mapping, each."""


class Outputs:
    """
    A table of the outputs of the proposal's records, and the output selected.

    Beside the table is the view that the buttons ``views`` pick: "Plot" of
    each array of the output, a view of the record's spec
    (:class:`~ess.apps.plotting.View`), or "Provenance", the provenance graph.

    An output is listed while a request may refer to it, so while its record is
    pending or completed. The output of a failed record is listed until removed.

    Parameters
    ----------
    refresh:
        Called once an output is removed. By default, lists the outputs again.
    views:
        The views of the records of each spec (:data:`~ess.apps.plotting.Views`),
        offered for a record of a bound spec, and drawn with
        :func:`~.figures.figure`, :class:`~ess.apps.plotting.Values` as a
        table of their text. Raises ``ValueError`` if one is titled "Plot" or
        "Provenance".
    """

    def __init__(
        self,
        client: Client,
        listing: Listing,
        refresh: Callable[[], object] | None = None,
        views: Views | None = None,
    ) -> None:
        self._client = client
        self._refresh = refresh or (lambda: self.refresh(Listing(client)))
        self._views = {
            name: {view.title: view for view in listed}
            for name, listed in (views or {}).items()
        }
        for name, titled in self._views.items():
            if taken := sorted(titled.keys() & {_PLOT, _PROVENANCE}):
                raise ValueError(f'{name}: {taken} are views of every record')
        self._removed: set[str] = set()
        self._fields: dict[str, Any] = {}  # of the output selected, if readable
        self._offering = False
        self.table = Table[tuple[str, str]](  # by record id and output name
            ['Type', 'Output', 'Status'],
            self._show,
            groupby=['Type'],
            hidden_columns=['Type'],
            widths={'Status': 90},
        )
        self.detail = pn.pane.Markdown('', sizing_mode='stretch_width')
        self.views = pn.widgets.RadioButtonGroup(options=[_PLOT, _PROVENANCE])
        self.views.param.watch(lambda _: self._pick(), 'value')
        self.remove_button = pn.widgets.Button(
            label='Remove',
            disabled=True,
            description="Drop the value of each of the record's outputs",
        )
        self.remove_button.on_click(lambda _: self.remove())
        self.graph = Graph(client)
        self.view = pn.Column(sizing_mode='stretch_width')
        self.refresh(listing)

    @property
    def selected(self) -> tuple[Record, str] | None:
        """The record and the name of the output selected, if one is."""
        if (selected := self.table.selected) is None:
            return None
        record, name = selected
        return self._records[record], name

    def select(self, record: Record, name: str) -> None:
        """Selects the output ``name`` of ``record``."""
        self.table.select((record.id, name))

    def refresh(self, listing: Listing) -> None:
        """
        Lists the outputs of ``listing``.

        The output selected stays selected if listed. Its view is drawn again
        only if its row changed, such as its status. A provenance graph is drawn
        again in any case.
        """
        self._listing = listing
        self._records = {r.id: r for r in listing.records}
        self.table.set(
            {
                (r.id, n): {
                    'Type': listing.type_name(r, n),
                    'Output': listing.output_label(r.ref(n)),
                    'Status': str(listing.status[r.id]),
                }
                for r in reversed(listing.records)
                if r.id not in self._removed
                for n in r.outputs
                if n in listing.readable[r.id] or listing.status[r.id] is Status.FAILED
            }
        )
        if self.views.value == _PROVENANCE:
            self.graph.refresh(listing)

    def _show(self) -> None:
        """Shows the output selected and its view, or nothing if none is."""
        selected = self.selected
        self.remove_button.disabled = selected is None
        self._fields = {}
        self.detail.object = ''
        if selected is not None:
            self.detail.object = self._describe(*selected)
            self._offer_views(selected[0])
        self._show_view()

    def _describe(self, record: Record, name: str) -> str:
        """The Markdown about an output; sets ``_fields`` if its value is readable."""
        listing = self._listing
        spec = listing.specs.get(record.id)
        status = listing.status[record.id]
        lines = [f'### {listing.output_label(record.ref(name))}: {status}']
        if spec is not None and (about := _about(spec.outputs.model_fields[name])):
            lines.append(about)
        lines.append(f'**Record** {listing.labels[record.id]}')
        if status is Status.FAILED:
            lines.append(f'**Failure** {self._client.failure(record)}')
        elif status is Status.COMPLETED:
            try:
                self._fields = self._client.describe(record, name)
            except NotReadable as error:
                lines.append(f'**Value** not readable: {error}')
            else:
                lines.append(f'**Value**\n\n{_summary(self._fields)}')
        return '\n\n'.join(lines)

    def _offer_views(self, record: Record) -> None:
        """
        Offers the views of the record's spec, if it is bound.

        Picks the plot if the view picked is not offered.
        """
        bound = record.id in self._listing.specs
        own = self._views.get(record.spec.name, {}) if bound else {}
        options = [_PLOT, *own, _PROVENANCE]
        value = self.views.value if self.views.value in options else _PLOT
        self._offering = True  # the caller shows the view
        try:
            self.views.param.update(options=options, value=value)
        finally:
            self._offering = False

    def _pick(self) -> None:
        if not self._offering:
            self._show_view()

    def _show_view(self) -> None:
        """Shows the view picked of the output selected."""
        self.view.objects = []
        if (selected := self.selected) is None:
            return
        record, name = selected
        if self.views.value == _PROVENANCE:
            self.graph.show(record, self._listing)
            self.view.objects = [self.graph.panel()]
        elif self.views.value != _PLOT:
            self.view.objects = [self._drawn(record, self.views.value)]
        elif self._fields:
            self.view.objects = self._plot(record, name)

    def _drawn(self, record: Record, title: str) -> Any:
        """The view ``title`` of ``record``, or its failure as text."""
        if self._listing.status[record.id] is not Status.COMPLETED:
            return pn.pane.Markdown('')
        try:
            view = self._views[record.spec.name][title]
            model = self._listing.specs[record.id].outputs
            shown = evaluate(view, self._client, record, model)
            if isinstance(shown, Values):
                return _values_pane(shown, self._listing.labels[record.id])
            return _figure_pane(figure(shown))
        except Exception as error:  # a view is code of the application
            return pn.pane.Markdown(
                f'{title} failed: `{type(error).__name__}: {error}`'
            )

    def _plot(self, record: Record, name: str) -> list[Any]:
        """A figure for each array field of the output, and each array in a mapping."""
        label = self._listing.output_label(record.ref(name))
        if record.id in self._listing.specs:
            group = self._listing.is_group(record, name)
        else:  # read as stored: only the value shows whether it is a group
            group = set(self._fields) != {name}
        fields: dict[str, tuple[_Path, ArrayInfo]] = {}  # by title
        entries: dict[str, tuple[_Path, ArrayInfo]] = {}  # of a mapping, by title
        for n, info in self._fields.items():
            title, path = (f'{label} {n}', (n,)) if group else (label, ())
            if isinstance(info, ArrayInfo):
                fields[title] = (path, info)
            elif isinstance(info, Mapping):  # such as an array per detector bank
                entries |= _arrays(info, title, path)

        @functools.cache
        def whole() -> Any:
            return self._client.output(record, name)

        def read(select: Selection) -> Any:
            return self._client.output(record, name, select=select)

        def cut_of(path: _Path) -> Callable[[Selection], Any]:
            # A selection slices each array of an output that has the dimension,
            # but the arrays of a mapping differ in sizes. So such an array is
            # read whole once, and cut here.
            return lambda select: selected(_field(whole(), path), select)

        cuts = [
            _Cut(read, path, title, info.sizes)
            for title, (path, info) in fields.items()
            if slider_dims(info.sizes)
        ]
        views: list[Any] = []
        if plain := {t: p for t, (p, i) in fields.items() if not slider_dims(i.sizes)}:
            # Drawn from the first cut, which holds whole each field that lacks
            # the dimensions of its sliders.
            value = cuts[0].value if cuts else whole()
            if value is not None:
                views += [_figure(t, _field(value, p)) for t, p in plain.items()]
        for title, (path, info) in entries.items():
            if slider_dims(info.sizes):
                cuts.append(_Cut(cut_of(path), (), title, info.sizes))
            else:
                views.append(_figure(title, _field(whole(), path)))
        return views + [cut.view for cut in cuts]

    def remove(self) -> None:
        """Releases the record of the output selected, and stops listing its outputs."""
        if (selected := self.selected) is None:
            return
        record, _ = selected
        self._client.release(record)
        self._removed.add(record.id)
        self._refresh()

    def panel(self) -> Any:
        return with_sidebar(
            [self.table.widget, self.remove_button, self.detail],
            [self.views, self.view],
        )


class _Cut:
    """
    The sliders of an array of more than two dimensions, and the plot of the cut
    they pick.

    A slider calls ``read`` with the selection, and draws the array at ``path``
    of what it returns, once the slider is released. ``value`` holds what
    ``read`` returned last.
    """

    def __init__(
        self,
        read: Callable[[Selection], Any],
        path: _Path,
        title: str,
        sizes: Mapping[str, int],
    ) -> None:
        self._read = read
        self._path = path
        self._title = title
        self.value: Any = None
        self.sliders = {
            dim: pn.widgets.IntSlider(label=dim, start=0, end=sizes[dim] - 1, value=0)
            for dim in slider_dims(sizes)
        }
        self.view = pn.Column(*self.sliders.values(), pn.pane.Markdown(''))
        for slider in self.sliders.values():
            slider.param.watch(lambda _: self.draw(), 'value_throttled')
        self.draw()

    def draw(self) -> None:
        """Reads the cut at the positions of the sliders, and draws it."""
        select = {dim: slider.value for dim, slider in self.sliders.items()}
        where = ', '.join(f'{dim}={i}' for dim, i in select.items())
        try:
            self.value = self._read(select)
        except NotReadable as error:
            shown = pn.pane.Markdown(f'{self._title}: not readable: {error}')
        else:
            array = _field(self.value, self._path)
            shown = _figure(f'{self._title} ({where})', array)
        self.view.objects = [*self.sliders.values(), shown]


def _arrays(
    mapping: Mapping[str, Any], title: str, path: _Path
) -> dict[str, tuple[_Path, ArrayInfo]]:
    """The arrays in ``mapping`` and in the mappings it holds, by title."""
    found: dict[str, tuple[_Path, ArrayInfo]] = {}
    for key, info in mapping.items():
        if isinstance(info, ArrayInfo):
            found[f'{title} {key}'] = ((*path, key), info)
        elif isinstance(info, Mapping):
            found |= _arrays(info, f'{title} {key}', (*path, key))
    return found


def _field(value: Any, path: _Path) -> Any:
    """
    The array at ``path`` in ``value``: each key is a field of a group, or a key
    of a mapping such as a ``DataGroup``.
    """
    for key in path:
        value = value[key] if isinstance(value, Mapping) else getattr(value, key)
    return value


def _about(info: FieldInfo) -> str | None:
    """
    The description of an output, else the first paragraph of the docstring of
    its type if that is a group.
    """
    if info.description:
        return info.description
    tp = field_types.value_type(info.annotation)
    if field_types.is_group(tp) and tp.__doc__:
        return inspect.cleandoc(tp.__doc__).split('\n\n')[0]
    return None


def _summary(fields: Mapping[str, Any], indent: str = '') -> str:
    """The fields of an output, each in brief, and a mapping as a nested list."""
    lines = []
    for n, value in fields.items():
        if isinstance(value, Mapping):
            lines += [f'{indent}- {n}:', _summary(value, indent + '  ')]
        else:
            lines.append(f'{indent}- {n}: {_brief(value)}')
    return '\n'.join(lines)


def _brief(value: Any) -> str:
    """An array by its sizes, unit and coordinates, a plain value as its text."""
    if isinstance(value, ArrayInfo):
        unit = '' if value.unit is None else f' [{value.unit}]'
        sizes = ', '.join(f'{d}: {n}' for d, n in value.sizes.items())
        names = f', coordinates {", ".join(value.coords)}' if value.coords else ''
        return f'array ({sizes}){unit}{names}'
    if isinstance(value, sc.DataArray):  # 0-D: describe gives ArrayInfo for others
        value = value.data
    try:
        return text(value)
    except TypeError:  # not plain, such as a list or a file
        return repr(value)


def _figure_pane(drawn: Drawn) -> Any:
    """A Panel pane of a plopp figure, scaled to the width it has, up to a limit."""
    return pn.pane.Matplotlib(
        drawn.fig, tight=True, sizing_mode='stretch_width', max_width=900
    )


def _values_pane(values: Values, record: str) -> Any:
    """
    A Panel pane of ``values`` of the record labelled ``record``: a row per
    label, with the text of its value, a line per line of the text.
    """
    if not (texts := values.texts()):
        return pn.pane.Markdown(f'{record} has no output to show.')
    lines = [html.escape(t).replace('\n', '<br>') for t in texts.values()]
    frame = pd.DataFrame({'': lines}, index=[html.escape(label) for label in texts])
    return pn.pane.DataFrame(frame, header=False, escape=False)


def _figure(title: str, array: Any) -> Any:
    return _figure_pane(pp.plot(array, title=title))
