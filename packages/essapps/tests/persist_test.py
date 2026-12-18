# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""Persisting outputs: what the store keeps, who reads it, and a restart."""

import gc
import shutil
import threading
import uuid
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, Field

from ess.apps import (
    Client,
    NotCleared,
    NotReadable,
    Record,
    RecordFailed,
    Status,
    SubmitError,
    Template,
    Workspace,
    file,
    local,
)
from ess.apps.folder import FolderStore
from ess.apps.log import Finished, Log
from ess.apps.testing import (
    FakeFiles,
    FakeStore,
    StagedFunction,
    list_driver,
    read_file,
)
from ess.spec import (
    Binding,
    Referenced,
    RunFile,
    WorkflowSpec,
    function_binding,
)


class Amount(BaseModel):
    """
    A number that one workflow outputs and another takes: a group, since a
    reference stands for a group only.
    """

    value: float


class Box:
    def __init__(self, value: float) -> None:
        self.value = value


class RunParams(BaseModel):
    sample: RunFile


class Loaded(BaseModel):
    value: Amount
    extra: Amount
    note: Amount | None = None


class SourceParams(BaseModel):
    source: Referenced[Amount]


class OffsetParams(BaseModel):
    source: Referenced[Amount]
    shift: Referenced[Amount]


class TotalParams(BaseModel):
    part: list[Referenced[Amount]] = Field(min_length=1)


class Value(BaseModel):
    value: Amount


class Listed(BaseModel):
    value: list[float]


class Boxed(BaseModel, arbitrary_types_allowed=True):
    """
    A group that holds a data value, so a reference fills its place,
    ``Referenced[...]``.
    """

    box: Box


class BoxOutputs(BaseModel):
    value: Boxed


class BoxParams(BaseModel):
    source: Referenced[Boxed]


def _spec(
    name: str,
    params: type[BaseModel],
    outputs: type[BaseModel],
    tables: tuple[str, ...] = (),
) -> WorkflowSpec[Any, Any]:
    return WorkflowSpec(
        name=name,
        version=1,
        title=name,
        description=name,
        params=params,
        outputs=outputs,
        tables=tables,
    )


LOAD = _spec('load', RunParams, Loaded)
SHIFT = _spec('shift', SourceParams, Value)
TOTAL = _spec('total', TotalParams, Value, tables=('part',))
LIST = _spec('list', RunParams, Listed)  # a value that can be changed in place
BOX = _spec('box', RunParams, BoxOutputs)  # a value that can be referenced weakly
UNBOX = _spec('unbox', BoxParams, Value)
OFFSET = _spec('offset', OffsetParams, Value)


def _sample(n: int) -> dict[str, Any]:
    return {'sample': file(run=n)}


class GatedStore(FakeStore):
    """
    A fake store whose writes wait until ``gate`` is set; ``entered`` is set
    once one waits. ``forgotten`` holds the values it no longer holds, as if
    dropped to free disk space, by record and output. ``reads`` holds each
    value read, by record and output.
    """

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.forgotten: set[tuple[str, str]] = set()
        self.reads: list[tuple[str, str]] = []

    def write(self, record: str, output: str, value: Any) -> None:
        self.entered.set()
        assert self.gate.wait(timeout=5), 'a test left the gate closed'
        super().write(record, output, value)

    def read(self, record: str, output: str, tp: Any) -> Any:
        if (record, output) in self.forgotten:
            raise KeyError((record, output))
        self.reads.append((record, output))
        return super().read(record, output, tp)


@pytest.fixture
def files(tmp_path: Path) -> FakeFiles:
    files = FakeFiles(proposal='p1', directory=tmp_path)
    for n in (1, 2):
        files.measure(n, float(n))
    return files


@pytest.fixture
def store() -> GatedStore:
    return GatedStore()


@pytest.fixture
def loading() -> Iterator[threading.Event]:
    """Set to let LOAD finish; set again at the end of a test."""
    event = threading.Event()
    event.set()
    yield event
    event.set()


@pytest.fixture
def loaded() -> list[float]:
    """The run that each call of LOAD's workflow read."""
    return []


@pytest.fixture
def entered() -> threading.Event:
    """Set each time LOAD's workflow is entered, once it has read its run."""
    return threading.Event()


@pytest.fixture
def boxes() -> list[weakref.ref[Box]]:
    """A weak reference to each value that BOX returned."""
    return []


@pytest.fixture
def bind(
    loading: threading.Event,
    loaded: list[float],
    entered: threading.Event,
    boxes: list[weakref.ref[Box]],
) -> list[Binding]:
    def load(params: RunParams) -> Loaded:
        run = read_file(params.sample)
        loaded.append(run)
        entered.set()
        loading.wait(timeout=5)
        return Loaded(value=Amount(value=run), extra=Amount(value=-run))

    def box(params: RunParams) -> BoxOutputs:
        boxes.append(weakref.ref(value := Box(read_file(params.sample))))
        return BoxOutputs(value=Boxed(box=value))

    def total(params: TotalParams) -> Value:
        return Value(value=Amount(value=sum(part.value for part in params.part)))

    def shift(params: SourceParams) -> Value:
        return Value(value=Amount(value=params.source.value + 10.0))

    def offset(params: OffsetParams) -> Value:
        return Value(value=Amount(value=params.source.value + params.shift.value))

    return [
        function_binding(LOAD, load),
        function_binding(SHIFT, shift),
        list_driver(TOTAL, total),
        function_binding(LIST, lambda p: Listed(value=[read_file(p.sample)])),
        function_binding(BOX, box),
        function_binding(
            UNBOX, lambda p: Value(value=Amount(value=p.source.box.value))
        ),
        StagedFunction(OFFSET, offset),
    ]


@pytest.fixture
def log() -> Log:
    return Log()


@pytest.fixture
def workers() -> int:
    """The workspace's threads; a test that needs requests to run at once sets more."""
    return 1


@pytest.fixture
def workspace(
    files: FakeFiles,
    store: GatedStore,
    bind: list[Binding],
    log: Log,
    workers: int,
) -> Iterator[Workspace]:
    workspace = Workspace(
        proposal='p1', files=files, bind=bind, workers=workers, store=store, log=log
    )
    yield workspace
    store.gate.set()
    workspace.close()


@pytest.fixture
def connect(workspace: Workspace) -> Callable[[], Client]:
    return lambda: Client(workspace, submitter='anna')


@pytest.fixture
def client(connect: Callable[[], Client]) -> Client:
    return connect()


def test_a_value_the_store_no_longer_holds_cannot_be_read(
    client: Client, store: GatedStore
) -> None:
    load = client.compute(LOAD, params=_sample(1), persist=True)
    store.forgotten.add((load.id, 'value'))

    with pytest.raises(NotReadable, match='the store no longer holds'):
        client.output(load, 'value')


def test_persisted_at_submission_the_store_keeps_the_outputs_named(
    client: Client, connect: Callable[[], Client], store: GatedStore
) -> None:
    load = client.compute(LOAD, params=_sample(1), persist=('value',))

    other = connect()
    assert other.output(load, 'value') == Amount(value=1.0)
    assert (load.id, 'value') in store
    assert (load.id, 'extra') not in store
    with pytest.raises(NotReadable, match='is neither in memory nor persisted'):
        client.output(load, 'extra')  # dropped once the record completed
    with pytest.raises(SubmitError, match='is neither in memory nor persisted'):
        client.submit(SHIFT, params={'source': load.ref('extra')})
    shift = other.compute(SHIFT, params={'source': load.ref('value')})
    assert other.output(shift, 'value') == Amount(value=11.0)


def test_a_record_persisted_at_submission_completes_once_written(
    client: Client, store: GatedStore
) -> None:
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)

    assert client.status(load) is Status.PENDING
    store.gate.set()
    assert client.wait(load) is Status.COMPLETED
    assert client.output(load) == {
        'value': Amount(value=1.0),
        'extra': Amount(value=-1.0),
    }


@pytest.mark.xfail(
    strict=True,
    reason='A record cancelled while its workflow runs still writes its persisted '
    'outputs to the store',
)
def test_a_record_cancelled_while_it_runs_writes_nothing_to_the_store(
    workspace: Workspace,
    client: Client,
    store: GatedStore,
    loading: threading.Event,
    entered: threading.Event,
) -> None:
    loading.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)
    assert entered.wait(timeout=5)  # in its workflow
    client.cancel(load)
    loading.set()
    workspace.close()  # waits for the workflow running

    assert (load.id, 'value') not in store


def test_a_record_cancelled_while_it_runs_is_not_cleared_until_its_workflow_ends(
    client: Client,
    store: GatedStore,
    loading: threading.Event,
    entered: threading.Event,
) -> None:
    loading.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)
    assert entered.wait(timeout=5)  # in its workflow
    client.cancel(load)

    with pytest.raises(NotCleared, match=f'^record {load.id} is still running$'):
        client.clear(load)
    loading.set()
    client.wait(client.submit(LOAD, params=_sample(2)))  # after it, on the one worker
    client.clear(load)
    assert (load.id, 'value') not in store


def test_a_failed_write_fails_a_record_persisted_at_submission(
    client: Client, store: GatedStore
) -> None:
    store.fill()
    load = client.submit(LOAD, params=_sample(1), persist=True)

    assert client.wait(load) is Status.FAILED
    assert client.failure(load) == 'the write failed: OSError: no space left on device'
    with pytest.raises(RecordFailed, match='no space left'):
        client.output(load, 'value')
    with pytest.raises(SubmitError, match='failed'):
        client.submit(SHIFT, params={'source': load.ref('value')})


def test_a_failed_write_is_logged_with_its_traceback(
    client: Client, store: GatedStore, caplog: pytest.LogCaptureFixture
) -> None:
    store.fill()
    load = client.submit(LOAD, params=_sample(1), persist=True)

    client.wait(load)

    (logged,) = [r for r in caplog.records if r.exc_info]
    assert logged.exc_info is not None
    assert isinstance(logged.exc_info[1], OSError)
    assert load.id in logged.getMessage()


def test_a_reader_of_a_record_persisted_at_submission_fails_with_its_write(
    client: Client, store: GatedStore
) -> None:
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)
    shift = client.submit(SHIFT, params={'source': load.ref('value')})
    store.fill()
    store.gate.set()

    assert client.wait([load, shift]) == [Status.FAILED, Status.FAILED]
    assert client.failure([load, shift]) == [
        'the write failed: OSError: no space left on device',
        f'record {load.id} failed',
    ]


def test_persisting_is_refused_for_what_cannot_be_persisted(
    client: Client, files: FakeFiles
) -> None:
    zero = Amount(value=0.0)

    with pytest.raises(SubmitError, match=r"no outputs \['other'\] to persist"):
        client.submit(LOAD, params=_sample(1), persist=('other',))
    with local(
        proposal='p1',
        files=files,
        bind=[function_binding(LOAD, lambda p: Loaded(value=zero, extra=zero))],
    ) as alone:
        with pytest.raises(SubmitError, match='needs a store'):
            alone.submit(LOAD, params=_sample(1), persist=True)


def test_an_output_the_workflow_did_not_return_is_persisted_as_not_returned(
    client: Client, connect: Callable[[], Client]
) -> None:
    load = client.compute(LOAD, params=_sample(1), persist=True)

    with pytest.raises(NotReadable, match='did not return it'):
        connect().output(load, 'note')
    assert connect().output(load) == {
        'value': Amount(value=1.0),
        'extra': Amount(value=-1.0),
    }


def test_a_frozen_accumulator_persisted_is_kept_by_the_store(
    client: Client, connect: Callable[[], Client]
) -> None:
    load = client.compute(LOAD, params=_sample(1))
    total = client.accumulator(Template(TOTAL, blanks=('part',)))
    total.push(part=[load.ref('value')])
    frozen = client.freeze(total, persist=True)

    assert connect().output(frozen, 'value') == Amount(value=1.0)
    assert client.output(frozen, 'value') == Amount(value=1.0)
    with pytest.raises(NotReadable, match=f'read record {frozen.id} instead'):
        client.output(total, 'value')


def test_closing_cancels_what_persists_nothing_and_runs_what_persisted_work_reads(
    workspace: Workspace,
    client: Client,
    store: GatedStore,
    log: Log,
    loading: threading.Event,
) -> None:
    loading.clear()
    load = client.submit(LOAD, params=_sample(1))
    shifted = client.submit(SHIFT, params={'source': load.ref('value')}, persist=True)
    other = client.submit(LOAD, params=_sample(2))
    threading.Timer(0.05, loading.set).start()
    workspace.close()

    finished = {e.record: e.status for e in log if isinstance(e, Finished)}
    assert [finished[r.id] for r in (load, shifted, other)] == [
        Status.COMPLETED,
        Status.COMPLETED,
        Status.CANCELLED,
    ]
    assert (shifted.id, 'value') in store


def test_closing_a_local_client_waits_until_what_is_persisted_is_written(
    files: FakeFiles, bind: list[Binding], store: GatedStore
) -> None:
    client = local(proposal='p1', files=files, bind=bind, store=store)
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)
    closing = threading.Thread(target=client.close)
    closing.start()
    closing.join(timeout=0.1)
    assert closing.is_alive()

    store.gate.set()
    closing.join(timeout=5)
    assert (load.id, 'value') in store


def test_clearing_a_record_held_in_memory_lets_go_of_its_values(
    client: Client, boxes: list[weakref.ref[Box]]
) -> None:
    box = client.compute(BOX, params=_sample(1))

    client.clear(box)

    gc.collect()
    assert boxes[0]() is None


class PausedStore(FolderStore):
    """A folder store whose reads wait until ``go`` is set; ``reading`` is set then."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.go = threading.Event()
        self.go.set()
        self.reading = threading.Event()

    def read(self, record: str, output: str, tp: Any) -> Any:
        self.reading.set()
        assert self.go.wait(timeout=5), 'a test left the reads paused'
        return super().read(record, output, tp)


def test_a_read_that_a_clear_overtakes_raises_that_the_outputs_are_cleared(
    files: FakeFiles, bind: list[Binding], tmp_path: Path
) -> None:
    store = PausedStore(tmp_path / 'store')
    with local(proposal='p1', files=files, bind=bind, store=store) as client:
        load = client.compute(LOAD, params=_sample(1), persist=True)
        store.go.clear()
        with ThreadPoolExecutor() as pool:
            read = pool.submit(client.output, load, 'value')
            assert store.reading.wait(timeout=5)
            client.clear(load)
            store.go.set()
            with pytest.raises(NotReadable, match='its outputs are cleared'):
                read.result(timeout=5)


def test_a_record_lets_go_of_its_references_before_its_write(
    client: Client, store: GatedStore, boxes: list[weakref.ref[Box]]
) -> None:
    box = client.submit(BOX, params=_sample(1))
    store.gate.clear()
    unbox = client.submit(UNBOX, params={'source': box.ref('value')}, persist=True)
    client.release(box)  # only ``unbox`` reads it
    assert store.entered.wait(timeout=5)

    gc.collect()
    assert boxes[0]() is None  # dropped while the write of ``unbox`` waits
    assert client.status(unbox) is Status.PENDING
    store.gate.set()
    assert client.wait(unbox) is Status.COMPLETED


def test_another_client_reads_a_persisted_value_from_the_store(
    client: Client, connect: Callable[[], Client]
) -> None:
    listed = client.compute(LIST, params=_sample(1), persist=True)
    other = connect()

    other.output(listed, 'value').append(99.0)
    assert client.output(listed, 'value') == [1.0]
    assert other.output(listed, 'value') == [1.0]


def test_references_to_one_persisted_output_read_it_from_the_store_once(
    client: Client, store: GatedStore
) -> None:
    load = client.compute(LOAD, params=_sample(1), persist=('value',))
    assert client.output(load, 'value') == Amount(value=1.0)  # from the store
    store.reads.clear()

    both = {'source': load.ref('value'), 'shift': load.ref('value')}
    offset = client.compute(OFFSET, params=both)

    assert client.output(offset, 'value') == Amount(value=2.0)
    assert store.reads == [(load.id, 'value')]


# A restart over the same log and store


@pytest.fixture
def start(
    files: FakeFiles, bind: list[Binding], store: GatedStore
) -> Iterator[Callable[..., Client]]:
    """
    A client of a new workspace over the log at a path, with the same store and
    ``workers`` threads; closing the client closes the workspace.
    """
    workspaces: list[Workspace] = []

    def start(path: Path, workers: int = 1) -> Client:
        workspace = Workspace(
            proposal='p1',
            files=files,
            bind=bind,
            workers=workers,
            log=Log(path),
            store=store,
        )
        workspaces.append(workspace)
        return Client(workspace, submitter='anna', on_close=workspace.close)

    yield start
    store.gate.set()
    for workspace in workspaces:
        workspace.close()


@pytest.fixture
def restart(
    tmp_path: Path, start: Callable[[Path], Client]
) -> Callable[[Path], Client]:
    """A client of a workspace over a copy of a log, as if the old one had stopped."""

    def restart(path: Path) -> Client:
        copy = tmp_path / uuid.uuid4().hex
        shutil.copy(path, copy)
        return start(copy)

    return restart


def _referenced(client: Client, record: Record) -> tuple[str, ...]:
    """The outputs of the record that a submission of the client may reference."""
    accepted = []
    for name in record.outputs:
        try:
            client.submit(SHIFT, params={'source': record.ref(name)})
        except SubmitError:
            continue
        accepted.append(name)
    return tuple(accepted)


def test_readable_gives_every_output_returned_of_a_record_the_workspace_keeps(
    client: Client,
) -> None:
    load = client.compute(LOAD, params=_sample(1))  # returns no note

    assert client.readable(load) == ('value', 'extra') == _referenced(client, load)


def test_readable_gives_every_output_of_a_pending_record_without_waiting(
    client: Client, loading: threading.Event
) -> None:
    loading.clear()
    load = client.submit(LOAD, params=_sample(1))

    assert client.readable(load) == ('value', 'extra', 'note')
    assert client.status(load) is Status.PENDING
    assert _referenced(client, load) == ('value', 'extra', 'note')
    loading.set()


def test_readable_gives_nothing_of_a_record_released_and_the_same_to_every_client(
    client: Client, connect: Callable[[], Client]
) -> None:
    other = connect()
    released, kept = (
        client.compute(LOAD, params=_sample(1)),
        client.compute(LOAD, params=_sample(2)),
    )
    client.release(released)

    assert client.readable([released, kept]) == [(), ('value', 'extra')]
    assert other.readable({'released': released, 'kept': kept}) == {
        'released': (),
        'kept': ('value', 'extra'),
    }
    assert _referenced(client, released) == _referenced(other, released) == ()
    assert _referenced(other, kept) == ('value', 'extra')


def test_readable_gives_the_outputs_persisted_to_every_client(
    client: Client, connect: Callable[[], Client], store: GatedStore
) -> None:
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=('value',))
    other = connect()

    # The write is pending: a submission is accepted, and waits for it.
    assert client.readable(load) == other.readable(load) == ('value',)
    assert _referenced(other, load) == ('value',)
    store.gate.set()
    client.wait(load)
    assert client.readable(load) == other.readable(load) == ('value',)
    assert _referenced(client, load) == ('value',)


def test_readable_gives_nothing_whose_write_failed(
    client: Client, connect: Callable[[], Client], store: GatedStore
) -> None:
    store.fill()
    load = client.compute(LOAD, params=_sample(1), persist=('value',))
    other = connect()

    assert other.readable(load) == () == _referenced(other, load)
    assert client.readable(load) == ()


def test_readable_gives_nothing_of_a_record_that_failed_or_was_cancelled(
    client: Client, store: GatedStore, loading: threading.Event
) -> None:
    store.fill()
    failed = client.submit(LOAD, params=_sample(1), persist=True)
    client.wait(failed)
    loading.clear()
    cancelled = client.submit(LOAD, params=_sample(2))
    client.cancel(cancelled)

    assert client.status([failed, cancelled]) == [Status.FAILED, Status.CANCELLED]
    assert client.readable([failed, cancelled]) == [(), ()]
    assert _referenced(client, failed) == _referenced(client, cancelled) == ()
    loading.set()


def test_a_restart_fails_started_work_runs_persisted_work_and_cancels_the_rest(
    tmp_path: Path,
    start: Callable[..., Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
    entered: threading.Event,
) -> None:
    first = start(tmp_path / 'log', workers=1)
    done = first.compute(LOAD, params=_sample(2), persist=('value',))
    loading.clear()
    entered.clear()
    # read by nothing persisted; holds the only worker, so the rest wait for it
    running = first.submit(LOAD, params=_sample(2))
    alone = first.submit(LOAD, params=_sample(2))  # read by nothing persisted
    load = first.submit(LOAD, params=_sample(1))  # read by persisted work
    total = first.submit(
        TOTAL, params={'part': [load.ref('value'), done.ref('value')]}, persist=True
    )
    assert entered.wait(timeout=5)  # ``running`` started

    again = restart(tmp_path / 'log')
    loading.set()

    records = [running, alone, load, total]
    assert again.wait(records) == [
        Status.FAILED,
        Status.CANCELLED,
        Status.COMPLETED,
        Status.COMPLETED,
    ]
    assert again.failure(records[:2]) == [
        'the workspace ended while it ran',
        'the workspace restarted',
    ]
    assert again.output(total, 'value') == Amount(value=3.0)


def test_a_restart_fails_persisted_work_that_reads_what_is_gone(
    tmp_path: Path,
    start: Callable[..., Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
) -> None:
    first = start(tmp_path / 'log', workers=1)
    kept = first.compute(LOAD, params=_sample(1))
    loading.clear()
    first.submit(LOAD, params=_sample(1))  # holds the only worker
    pending = first.submit(LOAD, params=_sample(2))
    total = first.accumulator(Template(TOTAL, blanks=('part',)))
    total.push(part=[pending.ref('value')])  # its state waits for ``pending``
    unpersisted = first.submit(
        TOTAL, params={'part': [kept.ref('value'), pending.ref('value')]}, persist=True
    )
    state = first.freeze(total)
    of_state = first.submit(SHIFT, params={'source': state.ref('value')}, persist=True)
    downstream = first.submit(
        SHIFT, params={'source': pending.ref('value')}, persist=True
    )

    again = restart(tmp_path / 'log')
    loading.set()

    records = [pending, unpersisted, state, of_state, downstream]
    assert again.wait(records) == [
        Status.COMPLETED,
        Status.FAILED,
        Status.FAILED,
        Status.FAILED,
        Status.COMPLETED,
    ]
    assert again.failure(records[1:4]) == [
        f'the workspace restarted: record {kept.id} output value was not persisted',
        'the workspace restarted: the driver it reads is gone',
        f'the workspace restarted: record {state.id} failed',
    ]


@pytest.mark.xfail(
    strict=True,
    reason='At a restart, a pending record that persists nothing runs although the '
    'only persisted record that reads it fails the restart rules',
)
def test_a_restart_cancels_what_only_failed_persisted_work_reads(
    tmp_path: Path,
    start: Callable[..., Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
) -> None:
    first = start(tmp_path / 'log', workers=1)
    kept = first.compute(LOAD, params=_sample(1))
    loading.clear()
    first.submit(LOAD, params=_sample(1))  # holds the only worker
    pending = first.submit(LOAD, params=_sample(2))
    total = first.submit(
        TOTAL, params={'part': [kept.ref('value'), pending.ref('value')]}, persist=True
    )

    again = restart(tmp_path / 'log')
    loading.set()

    assert again.wait([total, pending]) == [Status.FAILED, Status.CANCELLED]


def test_a_restart_runs_a_call_through_a_stage_as_its_plain_request(
    tmp_path: Path,
    start: Callable[..., Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
) -> None:
    first = start(tmp_path / 'log', workers=1)
    kept = first.compute(LOAD, params=_sample(1))
    stored = first.compute(LOAD, params=_sample(2), persist=('value',))
    stages = []
    for fixed in (kept, stored):
        stage = first.stage(
            Template(OFFSET, params={'source': fixed.ref('value')}, blanks=('shift',))
        )
        first.compute(stage, params={'shift': kept.ref('value')})  # stages it
        stages.append(stage)
    loading.clear()
    first.submit(LOAD, params=_sample(1))  # holds the only worker
    offset = first.submit(LOAD, params=_sample(2))
    calls = [
        first.submit(stage, params={'shift': offset.ref('value')}, persist=True)
        for stage in stages
    ]

    again = restart(tmp_path / 'log')
    loading.set()

    assert again.wait(calls) == [Status.FAILED, Status.COMPLETED]
    assert again.failure(calls[0]) == (
        f'the workspace restarted: record {kept.id} output value was not persisted'
    )
    assert again.output(calls[1], 'value') == Amount(value=4.0)


def test_a_restart_fails_a_call_through_a_stage_whose_fixed_value_was_cleared(
    tmp_path: Path,
    start: Callable[..., Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
) -> None:
    first = start(tmp_path / 'log', workers=1)
    stored = first.compute(LOAD, params=_sample(2), persist=('value',))
    stage = first.stage(
        Template(OFFSET, params={'source': stored.ref('value')}, blanks=('shift',))
    )
    first.compute(stage, params={'shift': stored.ref('value')})  # stages it
    loading.clear()
    first.submit(LOAD, params=_sample(1))  # holds the only worker
    offset = first.submit(LOAD, params=_sample(2))
    call = first.submit(stage, params={'shift': offset.ref('value')}, persist=True)
    first.clear(stored)  # the staged call no longer reads it

    again = restart(tmp_path / 'log')
    loading.set()

    assert again.wait(call) is Status.FAILED
    assert again.failure(call) == (
        f'the workspace restarted: record {stored.id}: its outputs are cleared'
    )


def test_a_restart_fails_a_record_that_was_running_and_does_not_run_it_again(
    tmp_path: Path,
    start: Callable[[Path], Client],
    restart: Callable[[Path], Client],
    loading: threading.Event,
    entered: threading.Event,
    loaded: list[float],
) -> None:
    first = start(tmp_path / 'log')
    loading.clear()
    load = first.submit(LOAD, params=_sample(1), persist=True)
    shift = first.submit(SHIFT, params={'source': load.ref('value')}, persist=True)
    assert entered.wait(timeout=5)  # ``load`` is in its workflow, ``shift`` waits

    again = restart(tmp_path / 'log')

    assert again.status([load, shift]) == [Status.FAILED, Status.FAILED]
    assert again.failure([load, shift]) == [
        'the workspace ended while it ran',
        f'the workspace restarted: record {load.id} failed',
    ]
    again.close()  # once every record it runs has finished
    assert loaded == [1.0]  # by the first workspace only
    loading.set()


def test_a_read_of_a_persisted_output_waits_for_its_write_and_no_other_does(
    client: Client, connect: Callable[[], Client], store: GatedStore
) -> None:
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=('value',))
    other = connect()

    with ThreadPoolExecutor() as pool:
        value = pool.submit(other.output, load, 'value')
        assert store.entered.wait(timeout=5)
        with pytest.raises(NotReadable, match='is neither in memory nor persisted'):
            other.output(load, 'extra')  # never written, so nothing to wait for
        store.gate.set()
        assert value.result(timeout=5) == Amount(value=1.0)


def test_a_pending_record_that_persists_outlives_its_release_and_its_last_reader(
    client: Client, store: GatedStore
) -> None:
    store.gate.clear()
    load = client.submit(LOAD, params=_sample(1), persist=True)
    shift = client.submit(SHIFT, params={'source': load.ref('value')})

    client.release(load)  # the store keeps it, not the workspace
    client.release(shift)  # cancels the reader, which lets go of ``load``

    assert client.status(load) is Status.PENDING
    store.gate.set()
    assert client.wait(load) is Status.COMPLETED
    assert client.output(load, 'value') == Amount(value=1.0)


def test_reading_every_output_gives_those_persisted(
    client: Client, connect: Callable[[], Client]
) -> None:
    load = client.compute(LOAD, params=_sample(1), persist=('value',))

    expected = {'value': Amount(value=1.0)}
    assert client.output(load) == expected
    assert connect().output(load) == expected


@pytest.mark.parametrize('workers', [2])  # SHIFT runs while LOAD waits
def test_a_persisted_value_is_read_from_the_store_while_a_reader_holds_it(
    client: Client,
    connect: Callable[[], Client],
    store: GatedStore,
    loading: threading.Event,
) -> None:
    kept = client.compute(LOAD, params=_sample(1))
    loading.clear()
    pending = client.submit(LOAD, params=_sample(2))
    store.gate.clear()
    shifted = client.submit(SHIFT, params={'source': kept.ref('value')}, persist=True)
    reader = client.submit(
        OFFSET,
        params={'source': shifted.ref('value'), 'shift': pending.ref('value')},
    )
    store.gate.set()
    client.wait(shifted)

    assert connect().output(shifted, 'value') == Amount(value=11.0)
    assert store.reads == [(shifted.id, 'value')]  # not the value ``reader`` holds
    loading.set()
    assert client.output(reader, 'value') == Amount(value=13.0)


def test_a_persisted_freeze_is_kept_by_the_store_alone(
    client: Client, store: GatedStore
) -> None:
    load = client.compute(LOAD, params=_sample(1))
    total = client.accumulator(Template(TOTAL, blanks=('part',)))
    total.push(part=[load.ref('value')])
    frozen = client.freeze(total, persist=True)
    client.wait(frozen)
    store.forgotten.add((frozen.id, 'value'))

    with pytest.raises(NotReadable, match='the store no longer holds'):
        client.output(frozen, 'value')
