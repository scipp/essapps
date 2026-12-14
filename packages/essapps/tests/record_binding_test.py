# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A binding that receives its record and a client (``RecordBinding``)."""

import shutil
import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from ess.apps import (
    Client,
    NotCleared,
    Record,
    RecordBinding,
    Status,
    Workspace,
)
from ess.apps.folder import FolderStore
from ess.apps.log import Log
from ess.apps.testing import FakeFiles, read_file
from ess.spec import (
    Referenced,
    RunFile,
    StageCall,
    WorkflowSpec,
    function_binding,
)


class Amount(BaseModel):
    value: float


class FindParams(BaseModel):
    sample: RunFile


class FindOutputs(BaseModel):
    amount: Amount


FIND = WorkflowSpec(
    name='find',
    version=1,
    title='Find',
    description='Reads an amount from a run.',
    params=FindParams,
    outputs=FindOutputs,
)


def find(params: FindParams) -> FindOutputs:
    return FindOutputs(amount=Amount(value=read_file(params.sample)))


class ReportParams(BaseModel):
    result: Referenced[Amount]
    note: str = ''


class ReportOutputs(BaseModel):
    text: str


REPORT = WorkflowSpec(
    name='report',
    version=1,
    title='Report',
    description='States what a record found and where it came from.',
    params=ReportParams,
    outputs=ReportOutputs,
)


class Report:
    """A record binding that reads through its client, as an export does."""

    spec = REPORT

    def __init__(self) -> None:
        self.calls: list[tuple[Record, Client]] = []
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()

    def compute_record(self, record: Record, client: Client) -> ReportOutputs:
        self.calls.append((record, client))
        self.started.set()
        self.gate.wait(10)
        ref = record.request.params['result']
        (result,) = client.records(ids=[ref.record])
        amount = client.output(result, ref.output)
        files = [f.file for f in client.provenance(result).files()]
        software = client.software(result)
        return ReportOutputs(
            text=f'{amount.value} from {", ".join(files)}, '
            f'{"with" if software else "without"} software'
        )


class CountingStore(FolderStore):
    """A folder store that counts the reads of each output."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.reads: list[tuple[str, str]] = []

    def read(self, record: str, output: str, tp: Any | None) -> Any:
        self.reads.append((record, output))
        return super().read(record, output, tp)


@pytest.fixture
def files(tmp_path: Path) -> FakeFiles:
    return FakeFiles('p1', tmp_path)


@pytest.fixture
def report() -> Report:
    return Report()


@pytest.fixture
def store(tmp_path: Path) -> CountingStore:
    return CountingStore(tmp_path / 'store')


@pytest.fixture
def start(
    tmp_path: Path, files: FakeFiles, report: Report, store: CountingStore
) -> Iterator[Callable[..., Client]]:
    """
    A client of a workspace with one worker over the log at a path, and the
    store in a folder, by default ``store``.
    """
    opened: list[Workspace] = []

    def start(log: Path, folder: Path | None = None) -> Client:
        workspace = Workspace(
            proposal='p1',
            files=files,
            bind=[function_binding(FIND, find), report],
            log=Log(log),
            store=store if folder is None else FolderStore(folder),
        )
        opened.append(workspace)
        return Client(workspace, submitter='anna', on_close=workspace.close)

    yield start
    report.gate.set()
    for workspace in opened:
        workspace.close()


@pytest.fixture
def client(tmp_path: Path, start: Callable[..., Client]) -> Client:
    return start(tmp_path / 'log.jsonl')


def _found(client: Client, files: FakeFiles) -> Record:
    run = files.measure(1, 3.0)
    return client.compute(FIND, params={'sample': run}, persist=True)


def test_a_record_binding_is_a_record_binding(report: Report) -> None:
    assert isinstance(report, RecordBinding)


def test_a_record_binding_receives_its_record_and_a_client_of_its_submitter(
    client: Client, files: FakeFiles, report: Report
) -> None:
    found = _found(client, files)
    record = client.compute(
        REPORT, params={'result': found.ref('amount')}, label='reports', member='1'
    )

    ((received, given),) = report.calls
    assert received == record
    assert given.submitter == 'anna'
    assert client.output(record, 'text') == '3.0 from uuid:run-1, with software'


def test_a_record_binding_reads_outputs_provenance_and_software_with_one_worker(
    client: Client, files: FakeFiles
) -> None:
    found = _found(client, files)
    record = client.compute(REPORT, params={'result': found.ref('amount')})

    assert client.status(record) is Status.COMPLETED


def test_the_workspace_reads_no_output_for_a_record_binding(
    client: Client, files: FakeFiles, report: Report, store: CountingStore
) -> None:
    found = _found(client, files)
    store.reads.clear()
    client.compute(REPORT, params={'result': found.ref('amount')}, persist=True)

    assert store.reads == [(found.id, 'amount')]  # the binding's own read


def test_what_a_record_binding_raises_fails_its_record(
    client: Client, files: FakeFiles, report: Report
) -> None:
    found = _found(client, files)
    report.compute_record = lambda record, client: 1 / 0  # type: ignore[method-assign]
    record = client.submit(REPORT, params={'result': found.ref('amount')})

    assert client.wait(record) is Status.FAILED
    assert client.failure(record) == 'ZeroDivisionError: division by zero'


def test_a_submission_to_a_record_binding_is_checked_as_any_other(
    client: Client, files: FakeFiles
) -> None:
    found = _found(client, files)

    with pytest.raises(Exception, match='note'):
        client.submit(REPORT, params={'result': found.ref('amount'), 'note': 1})


def test_an_output_that_a_running_record_binding_reads_cannot_be_cleared(
    client: Client, files: FakeFiles, report: Report
) -> None:
    found = _found(client, files)
    report.gate.clear()
    record = client.submit(REPORT, params={'result': found.ref('amount')})
    assert report.started.wait(10)

    with pytest.raises(NotCleared):
        client.clear(found)
    report.gate.set()
    assert client.wait(record) is Status.COMPLETED


def test_at_a_restart_a_pending_record_binding_runs_and_a_running_one_fails(
    tmp_path: Path,
    start: Callable[..., Client],
    client: Client,
    files: FakeFiles,
    report: Report,
) -> None:
    found = _found(client, files)
    report.gate.clear()  # the one worker runs the first report
    running = client.submit(
        REPORT, params={'result': found.ref('amount')}, persist=True
    )
    assert report.started.wait(10)
    pending = client.submit(
        REPORT, params={'result': found.ref('amount'), 'note': 'later'}, persist=True
    )
    # The log and the store as the process left them.
    shutil.copy(tmp_path / 'log.jsonl', tmp_path / 'copy.jsonl')
    shutil.copytree(tmp_path / 'store', tmp_path / 'store-copy')
    report.gate.set()

    again = start(tmp_path / 'copy.jsonl', tmp_path / 'store-copy')
    (first,) = again.records(ids=[running.id])
    (record,) = again.records(ids=[pending.id])

    assert again.wait(record) is Status.COMPLETED
    assert again.output(record, 'text') == '3.0 from uuid:run-1, with software'
    assert again.failure(first) == 'the workspace ended while it ran'


class _Staging(Report):
    def make_stage(self, fixed: Mapping[str, Any], blanks: Collection[str]) -> Any:
        raise NotImplementedError

    def compute(self, params: ReportParams) -> ReportOutputs:
        raise NotImplementedError


class _Accumulating(Report):
    def make_accumulator(
        self, fixed: Mapping[str, Any], blanks: Collection[str]
    ) -> StageCall[Any]:
        raise NotImplementedError

    def compute(self, params: ReportParams) -> ReportOutputs:
        raise NotImplementedError


@pytest.mark.parametrize('binding', [_Staging(), _Accumulating()])
def test_a_record_binding_that_serves_stages_or_accumulators_is_rejected(
    files: FakeFiles, binding: Report
) -> None:
    with pytest.raises(ValueError, match='serves plain requests only'):
        Workspace(proposal='p1', files=files, bind=[binding])
