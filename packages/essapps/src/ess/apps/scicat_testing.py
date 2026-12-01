# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A SciCat in memory for tests of :class:`~ess.apps.scicat.ScicatFiles`. It needs
the extra ``scicat``.

scitacean's ``FakeClient`` holds datasets but answers no queries, so
:class:`FakeCatalogue` extends it to answer the query of datasets that
``ScicatFiles`` sends::

    catalogue = FakeCatalogue()
    ref = catalogue.add(385, minutes=0, sample='water')
    ScicatFiles(catalogue, '336349').resolve(FileRef(file='run:385')) == ref
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from scitacean import PID, Profile, model
from scitacean.testing.client import FakeClient, FakeScicatClient

from ess.spec import FileRef

PROPOSAL = '336349'
"""The proposal of the datasets that :meth:`FakeCatalogue.add` makes by default."""
START = datetime(2026, 11, 25, 10, tzinfo=UTC)
"""The start of the first run, from which :meth:`FakeCatalogue.add` counts."""


class _QueryingScicat(FakeScicatClient):
    """
    scitacean's fake, answering a query of the v4 ``datasets`` endpoint as
    SciCat does: a field equals the value, or a list field holds it, and the
    file lists are included on request.
    """

    main: FakeCatalogue

    def call_endpoint(
        self,
        *,
        cmd: str,
        url: str,
        operation: str,
        data: Any = None,
        params: dict[str, Any] | None = None,
        version: str = 'v3',
    ) -> Any:
        if (cmd, url, version, data) != ('get', 'datasets', 'v4', None):
            raise NotImplementedError(f'{cmd} {version}/{url}')
        self.main.asked.append('datasets')
        if 'call_endpoint' in self.main.disabled:
            raise self.main.disabled['call_endpoint']
        query = json.loads((params or {})['filter'])
        found = [
            d
            for d in self.main.datasets.values()
            if all(_matches(getattr(d, k), v) for k, v in query['where'].items())
        ]
        limits = query.get('limits', {})
        skip = limits.get('skip', 0)
        page = found[skip : skip + limits.get('limit', 10)]
        included = query.get('include') == [{'relation': 'origdatablocks'}]
        blocks = self.main.orig_datablocks if included else None
        return [_answer(d, blocks) for d in page]


def _matches(field: Any, value: Any) -> bool:
    return value in field if isinstance(field, list) else field == value


def _answer(
    dataset: model.DownloadDataset,
    blocks: dict[PID, list[model.DownloadOrigDatablock]] | None,
) -> dict[str, Any]:
    """``dataset`` as JSON, with its file lists if ``blocks`` holds them."""
    answer = dataset.model_dump(mode='json', exclude_none=True)
    if blocks is not None:
        answer['origdatablocks'] = [
            b.model_dump(mode='json', exclude_none=True)
            for b in blocks.get(dataset.pid, [])
        ]
    return answer


class FakeCatalogue(FakeClient):
    """
    A SciCat in memory that answers queries.

    :attr:`asked` lists the queries, ``'datasets'`` for each page of a query
    of datasets. As in ``FakeClient``, a method named in :attr:`disabled`
    raises the error stored there, such as ``'call_endpoint'``.
    """

    def __init__(self) -> None:
        super().__init__(
            profile=Profile(url='https://scicat.invalid/api/v3', file_transfer=None)
        )
        self.asked: list[str] = []

    @property
    def scicat(self) -> _QueryingScicat:
        return _QueryingScicat(self, url='https://scicat.invalid/api/v3')

    def add(
        self,
        run: int | None,
        *,
        minutes: int | None = None,
        proposal: str = PROPOSAL,
        files: tuple[str, ...] = ('loki_{run}.hdf',),
        sample: str | None = None,
        name: str = 'title {run} - Proposal:{proposal} - Run: {run}',
    ) -> FileRef:
        """
        Adds a raw dataset of ``run`` and returns the identity of its file.

        The dataset starts ``minutes`` after :data:`START` and lists ``files``.
        ``{run}`` in ``files`` and ``name`` is replaced by the run, and
        ``{proposal}`` in ``name`` by the proposal. The default ``name`` is the
        one that the ingestor writes.
        """
        pid = PID(prefix='20.500.12269', pid=f'{proposal}-{run}-{len(self.datasets)}')
        self.datasets[pid] = model.DownloadDataset(
            pid=pid,
            type='raw',
            proposalIds=[proposal],
            runNumber=None if run is None else str(run),
            datasetName=name.format(run=run, proposal=proposal),
            startTime=None if minutes is None else START + timedelta(minutes=minutes),
            sourceFolder=f'/ess/data/loki/{proposal}',
            scientificMetadata=(
                {} if sample is None else {'sample_name': {'value': sample}}
            ),
        )
        ref = FileRef(file=f'pid:{pid}')
        self.set_files(ref, *(f.format(run=run) for f in files))
        return ref

    def set_files(self, ref: FileRef, *paths: str) -> None:
        """Sets the file list of the dataset of ``ref`` to ``paths``."""
        pid = PID.parse(ref.file.removeprefix('pid:'))
        self.orig_datablocks[pid] = [
            model.DownloadOrigDatablock(
                datasetId=pid,
                dataFileList=[
                    model.DownloadDataFile(path=path, size=1, time=START)
                    for path in paths
                ],
            )
        ]
