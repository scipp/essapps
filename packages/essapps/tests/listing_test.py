# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""A listing made from an earlier one equals a listing read in full."""

import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import BaseModel

from ess.apps import Client, Listing, Record, Workspace, local
from ess.apps.testing import CountingClient, FakeFiles, read_file
from ess.spec import (
    File,
    FileRef,
    OutputRef,
    Referenced,
    RunFile,
    WorkflowSpec,
    function_binding,
)

type Spec = WorkflowSpec[Any, Any]


class BeamCentre(BaseModel):
    x: float = 0.0
    y: float = 0.0


class FindParams(BaseModel):
    run: RunFile


class FindOutputs(BaseModel):
    centre: BeamCentre


class Sample(BaseModel):
    thickness: float


class ReduceParams(BaseModel):
    run: RunFile
    sample: Sample


class Total(BaseModel):
    value: float


class ReduceOutputs(BaseModel):
    total: Total


FIND: Spec = WorkflowSpec(
    name='find',
    version=1,
    title='Find centre',
    description='The beam centre in a run.',
    params=FindParams,
    outputs=FindOutputs,
)
REDUCE: Spec = WorkflowSpec(
    name='reduce',
    version=1,
    title='Reduce',
    description='The counts of a sample run per thickness.',
    params=ReduceParams,
    outputs=ReduceOutputs,
)


def find(params: FindParams) -> FindOutputs:
    return FindOutputs(centre=BeamCentre(x=read_file(params.run)['x']))


def reduce(params: ReduceParams) -> ReduceOutputs:
    counts = read_file(params.run)['counts']
    return ReduceOutputs(total=Total(value=counts / params.sample.thickness))


@pytest.fixture
def files(tmp_path: Path) -> FakeFiles:
    return FakeFiles('p1', tmp_path)


@pytest.fixture
def run(files: FakeFiles) -> FileRef:
    return files.measure(101, {'counts': 6.0, 'x': 1.5}, role='sample')


@pytest.fixture
def client(files: FakeFiles) -> Iterator[Client]:
    bind = [function_binding(FIND, find), function_binding(REDUCE, reduce)]
    workspace = Workspace(proposal='p1', files=files, bind=bind)
    yield Client(workspace, submitter='anna')
    workspace.close()


@pytest.fixture
def find_spec() -> Spec:
    return FIND


@pytest.fixture
def reduce_spec() -> Spec:
    return REDUCE


def same(left: Listing, right: Listing) -> bool:
    return (
        left.records == right.records
        and left.status == right.status
        and left.readable == right.readable
        and left.labels == right.labels
        and left.cursor == right.cursor
    )


def test_a_listing_with_previous_equals_a_full_listing(
    client: Client, find_spec: Spec, reduce_spec: Spec, run: FileRef
) -> None:
    client.compute(find_spec, params={'run': run})
    previous = Listing(client)
    client.compute(reduce_spec, params={'run': run, 'sample': {'thickness': 2.0}})
    client.compute(find_spec, params={'run': run})

    assert same(Listing(client, previous=previous), Listing(client))


def test_a_new_record_that_makes_two_labels_collide_changes_the_known_label(
    client: Client, find_spec: Spec, run: FileRef
) -> None:
    first = client.compute(find_spec, params={'run': run})
    previous = Listing(client)
    second = client.compute(find_spec, params={'run': run})
    if second.created.minute != first.created.minute:
        pytest.skip('a label holds the minute, and it changed between the records')

    listing = Listing(client, previous=previous)

    assert same(listing, Listing(client))
    assert listing.labels[first.id] != previous.labels[first.id]
    assert listing.labels[first.id] != listing.labels[second.id]


def test_the_previous_listing_is_not_modified(
    client: Client, find_spec: Spec, run: FileRef
) -> None:
    first = client.compute(find_spec, params={'run': run})
    previous = Listing(client)
    kept = (list(previous.records), dict(previous.status), dict(previous.labels))
    client.compute(find_spec, params={'run': run})

    Listing(client, previous=previous)

    assert (previous.records, previous.status, previous.labels) == kept
    assert previous.records == [first]


def test_a_known_record_that_finished_is_read_again(
    files: FakeFiles, run: FileRef
) -> None:
    gate = threading.Event()

    def find_at_the_gate(params: Any) -> Any:
        gate.wait()
        return find(params)

    bind = [function_binding(FIND, find_at_the_gate)]
    with local(proposal='p1', files=files, bind=bind) as client:
        try:
            record = client.submit(FIND, params={'run': run})
            previous = Listing(client)
            assert previous.pending == [record]
        finally:
            gate.set()
        client.wait(record)
        counting = CountingClient(client)

        listing = Listing(counting, previous=previous)  # type: ignore[arg-type]

        assert same(listing, Listing(client))
        assert dict(counting.reads) == {
            'records': 1,
            'status': 1,
            'readable': 1,
            'bound': 1,
        }


class CountingMetadata:
    """Delegates to a workspace and logs the files of each ``file_metadata`` call."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self.calls: list[list[FileRef]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._workspace, name)

    def file_metadata(self, refs: Sequence[FileRef]) -> list[dict[str, Any]]:
        self.calls.append(list(refs))
        return self._workspace.file_metadata(refs)


def test_a_listing_reads_the_metadata_of_its_files_in_one_call(
    files: FakeFiles,
) -> None:
    runs = [files.measure(n, {'counts': 1.0}) for n in (101, 102, 103)]
    workspace = Workspace(
        proposal='p1', files=files, bind=[function_binding(FIND, find)]
    )
    counting = CountingMetadata(workspace)
    client = Client(counting, submitter='anna')

    listed = Listing(client).files(File())

    assert list(listed.values()) == runs
    assert counting.calls == [runs]
    workspace.close()


def test_a_listing_lists_the_runs_of_several_roles_once(files: FakeFiles) -> None:
    runs = [files.measure(n, {'counts': 1.0}) for n in (101, 102)]
    workspace = Workspace(
        proposal='p1', files=files, bind=[function_binding(FIND, find)]
    )
    counting = CountingMetadata(workspace)
    client = Client(counting, submitter='anna')
    listing = Listing(client)

    for role in ('sample', 'background'):
        listing.files(File(role=role))

    assert counting.calls == [runs]
    workspace.close()


def test_a_role_of_another_kind_selects_what_the_file_holds(files: FakeFiles) -> None:
    beam = files.measure(1, {'counts': 1.0}, kind='calibration', role='direct_beam')
    files.measure(2, {'counts': 1.0}, kind='calibration', role='geometry')
    workspace = Workspace(
        proposal='p1', files=files, bind=[function_binding(FIND, find)]
    )
    client = Client(workspace, submitter='anna')

    listed = Listing(client).files(File(kind='calibration', role='direct_beam'))

    assert list(listed.values()) == [beam]
    workspace.close()


def test_files_of_a_marker_with_a_role_are_those_of_the_role_and_those_without_one(
    client: Client, files: FakeFiles
) -> None:
    files.measure(301, {'counts': 1.0}, role='sample')
    files.measure(302, {'counts': 1.0}, role='transmission')
    files.measure(303, {'counts': 1.0})
    listing = Listing(client)

    assert list(listing.files(File(role='sample'))) == ['run 301 (sample)', 'run 303']
    assert list(listing.files(File())) == [
        'run 301 (sample)',
        'run 302 (transmission)',
        'run 303',
    ]


@pytest.mark.parametrize(
    ('value', 'text'),
    [
        ([1, 2], '1, 2'),
        ({'x': 1}, '{"x":1}'),
        (None, 'none'),
        (2.5, '2.5'),
    ],
)
def test_the_text_of_a_value(value: Any, text: str, client: Client) -> None:
    assert Listing(client).text(value) == text


def test_the_text_of_files_is_their_labels(client: Client, run: FileRef) -> None:
    assert Listing(client).text([run, run]) == 'run 101, run 101'


def test_a_label_starts_with_the_origin_of_its_record_if_named(
    client: Client, find_spec: Spec, run: FileRef
) -> None:
    named = client.compute(find_spec, params={'run': run}, label='cans', member='2')
    unnamed = client.compute(find_spec, params={'run': run})

    def origin(record: Record) -> str | None:
        return None if record.label is None else f'row {record.member} of Cans'

    listing = Listing(client, origin=origin)

    time = f'{named.created.astimezone():%H:%M}'
    assert listing.output_label(named.ref('centre')) == (
        f'row 2 of Cans: BeamCentre ({time})'
    )
    assert listing.labels[named.id] == f'row 2 of Cans: Find centre ({time})'
    assert not listing.labels[unnamed.id].startswith('row')


class Columns(BaseModel):
    runs: list[RunFile]
    mask: Annotated[Path, File(kind='mask')]
    centre: Referenced[BeamCentre]
    factor: float | Referenced[float]


class TwoCentres(BaseModel):
    near: BeamCentre
    far: BeamCentre


TWO: Spec = WorkflowSpec(
    name='two',
    version=1,
    title='Two centres',
    description='Two beam centres in a run.',
    params=FindParams,
    outputs=TwoCentres,
)


def two(params: FindParams) -> TwoCentres:
    x = read_file(params.run)['x']
    return TwoCentres(near=BeamCentre(x=x), far=BeamCentre(x=-x))


def of_batch(record: Record) -> str | None:
    return None if record.label is None else f'row {record.member} of {record.label}'


def column(listing: Listing, name: str, *values: Any) -> list[str]:
    return listing.column_texts(values, Columns.model_fields[name])


def test_a_column_of_runs_shows_their_numbers(
    client: Client, files: FakeFiles, run: FileRef
) -> None:
    other = files.measure(102, {'counts': 1.0})

    assert column(Listing(client), 'runs', [run, other], [other]) == ['101, 102', '102']


def test_a_column_of_files_of_another_kind_shows_their_labels(
    client: Client, files: FakeFiles
) -> None:
    mask = files.measure(7, {'counts': 1.0}, kind='mask')

    assert column(Listing(client), 'mask', mask) == ['run 7']


def test_a_column_shows_an_output_by_the_key_of_its_row(
    client: Client, run: FileRef
) -> None:
    cans = [
        client.compute(FIND, params={'run': run}, label='Cans', member=m)
        for m in ('2', '3')
    ]
    listing = Listing(client, origin=of_batch)

    shown = column(listing, 'centre', *(r.ref('centre') for r in cans))

    assert shown == ['2', '3']
    assert listing.text(cans[0].ref('centre')).startswith('row 2 of Cans: BeamCentre')


def test_a_column_of_rows_of_two_batches_shows_the_origin_of_each(
    client: Client, run: FileRef
) -> None:
    can = client.compute(FIND, params={'run': run}, label='Cans', member='2')
    sample = client.compute(FIND, params={'run': run}, label='Samples', member='2')
    listing = Listing(client, origin=of_batch)

    shown = column(listing, 'centre', can.ref('centre'), sample.ref('centre'))

    assert shown == ['row 2 of Cans', 'row 2 of Samples']


def test_a_column_shows_which_output_of_a_spec_with_two_that_fit(
    files: FakeFiles, run: FileRef
) -> None:
    with local(proposal='p1', files=files, bind=[function_binding(TWO, two)]) as c:
        record = c.compute(TWO, params={'run': run}, label='Cans', member='2')
        listing = Listing(c, origin=of_batch)

        shown = column(listing, 'centre', record.ref('near'), record.ref('far'))

    assert shown == ['2: Near', '2: Far']


def test_an_output_of_a_row_with_a_newer_record_shows_its_time(
    client: Client, run: FileRef
) -> None:
    old = client.compute(FIND, params={'run': run}, label='Cans', member='2')
    new = client.compute(FIND, params={'run': run}, label='Cans', member='2')
    listing = Listing(client, origin=of_batch)

    shown = column(listing, 'centre', old.ref('centre'))

    assert shown == [f'2 ({old.created.astimezone():%H:%M})']
    assert column(listing, 'centre', new.ref('centre')) == ['2']


def test_outputs_whose_short_texts_are_equal_show_their_labels(
    client: Client, run: FileRef
) -> None:
    can = client.compute(FIND, params={'run': run}, label='Cans', member='2')
    sample = client.compute(FIND, params={'run': run}, label='Samples', member='2')
    listing = Listing(client, origin=lambda r: f'row {r.member}')
    refs = [can.ref('centre'), sample.ref('centre')]

    assert column(listing, 'centre', *refs) == [listing.text(r) for r in refs]


def test_an_output_of_a_record_of_no_row_shows_its_label(
    client: Client, run: FileRef
) -> None:
    record = client.compute(FIND, params={'run': run})
    listing = Listing(client, origin=of_batch)

    assert column(listing, 'centre', record.ref('centre')) == [
        listing.text(record.ref('centre'))
    ]


def test_an_output_with_a_key_shows_its_label(client: Client, run: FileRef) -> None:
    record = client.compute(FIND, params={'run': run}, label='Cans', member='2')
    keyed = OutputRef(record=record.id, output='centre', key='x')
    listing = Listing(client, origin=of_batch)

    assert column(listing, 'centre', keyed) == [listing.text(keyed)]


class Scaled(BaseModel):
    factor: float


SCALE: Spec = WorkflowSpec(
    name='scale',
    version=1,
    title='Scale',
    description='The factor of a run.',
    params=FindParams,
    outputs=Scaled,
)


def test_a_reference_in_a_column_that_also_takes_a_number_shows_its_batch_too(
    files: FakeFiles, run: FileRef
) -> None:
    bind = [function_binding(SCALE, lambda _: Scaled(factor=1.0))]
    with local(proposal='p1', files=files, bind=bind) as c:
        record = c.compute(SCALE, params={'run': run}, label='Cans', member='1')
        listing = Listing(c, origin=of_batch)

        shown = column(listing, 'factor', 1, record.ref('factor'))

    assert shown == ['1', 'row 1 of Cans']


def test_a_file_that_the_source_no_longer_has_is_looked_up_once(
    files: FakeFiles,
) -> None:
    gone = FileRef(file='uuid:run-404')
    workspace = Workspace(
        proposal='p1', files=files, bind=[function_binding(FIND, find)]
    )
    counting = CountingMetadata(workspace)
    listing = Listing(Client(counting, submitter='anna'))

    shown = column(listing, 'runs', [gone])

    assert (shown, listing.text(gone)) == (['uuid:run-404'], 'uuid:run-404')
    assert counting.calls == [[gone]]
    workspace.close()
