# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The notebooks of the docs run, so that what they show is what the code does."""

import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib as mpl
import pytest

from ess.apps import Client

DOCS = Path(__file__).parents[2] / 'docs'


def run_notebook(name: str) -> dict[str, Any]:
    """Run the code cells of a notebook in one namespace, without a kernel."""
    mpl.use('Agg')
    namespace: dict[str, Any] = {}
    cells = json.loads((DOCS / name).read_text())['cells']
    for number, cell in enumerate(cells):
        if cell['cell_type'] == 'code':
            code = compile(''.join(cell['source']), f'{name}, cell {number}', 'exec')
            exec(code, namespace)  # noqa: S102
    return namespace


def stop(namespace: dict[str, Any]) -> None:
    """What a stopping kernel does: closes clients, removes temporary folders."""
    for value in namespace.values():
        if isinstance(value, Client):
            value.close()
    for value in namespace.values():
        if isinstance(value, tempfile.TemporaryDirectory):
            value.cleanup()


def every_row_is_reduced_and_exported(namespace: dict[str, Any]) -> None:
    done, reduced = namespace['done'], namespace['workspace'] / 'reduced'
    assert list(done['status']) == ['done'] * 2
    assert all((reduced / key / 'iofq.h5').is_file() for key in done.index)


CHECKS: dict[str, Callable[[dict[str, Any]], None]] = {
    'loki-reduction.ipynb': lambda namespace: None,
    'loki-batch.ipynb': every_row_is_reduced_and_exported,
    'loki-app.ipynb': lambda namespace: None,
}


@pytest.mark.real_data
@pytest.mark.parametrize('name', list(CHECKS))
def test_a_notebook_runs_and_leaves_no_file_behind(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    namespace = run_notebook(name)
    try:
        CHECKS[name](namespace)
    finally:
        stop(namespace)
    assert list(tmp_path.iterdir()) == []
