# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
A toy reduction: a row is a sample run and its transmission run.
"""

import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

import pandas as pd
from ess.batch import (
    Batch,
    DefinitionStore,
    DefinitionWriteError,
    FilesTable,
    Intake,
    Linked,
    RowSource,
    rows_of,
)
from ess.batch.auto import Step
from ess.batch.definition import Key
from ess.batch.table import KEY
from pydantic import BaseModel, Field, ValidationError

from ess.apps import Client
from ess.apps.testing import FakeFiles, read_file
from ess.apps.writers import DatasetMetadata, Writer
from ess.spec import FileRef, OutputRef, Referenced, RunFile, WorkflowSpec


class Binning(BaseModel):
    bins: int = Field(default=2, ge=1)


class Offset(BaseModel):
    value: float = 0.0


class Params(BaseModel):
    binning: Binning = Field(default_factory=Binning)
    sample: RunFile
    transmission: RunFile
    thickness: Annotated[float, Field(ge=0)] = 1.0
    offset: Offset | Referenced[Offset] | None = None


UNKNOWN_OFFSET = OutputRef(record='0' * 32, output='offset')
"""
An offset of a record that the workspace does not hold. A batch takes it as a
setting, since only a submit checks the records that a value reads, and a
submit refuses it.
"""


def refuse_at_submit(batch: Batch) -> None:
    """Give ``batch`` the setting ``offset`` :data:`UNKNOWN_OFFSET`."""
    batch.settings = {**batch.settings, 'offset': UNKNOWN_OFFSET}


class Outputs(BaseModel):
    total: float


class FindParams(BaseModel):
    sample: RunFile


class FindOutputs(BaseModel):
    offset: Offset


class Part(Enum):
    """Names that differ from the values, as a form shows the names."""

    front = 1
    middle = 2
    rear = 3


class SeriesParams(BaseModel):
    runs: list[RunFile] = Field(min_length=1)
    parts: list[Part] = list(Part)


class RepeatedParams(BaseModel):
    sample_runs: list[RunFile] = Field(min_length=1)
    trans_runs: list[RunFile] = Field(min_length=1)
    binning: Binning = Field(default_factory=Binning)


STAGED = WorkflowSpec(
    name='staged',
    version=1,
    title='Staged',
    description='A toy.',
    params=Params,
    outputs=Outputs,
)


def _text(
    outputs: Mapping[str, Any], metadata: DatasetMetadata, directory: Path
) -> None:
    (directory / 'total.txt').write_text(f'{metadata.name}: {outputs["total"]}')


TEXT = Writer(
    name='text',
    title='Text',
    description='The name and the total in total.txt.',
    outputs=('total',),
    write=_text,
)

PLAIN = WorkflowSpec(
    name='plain',
    version=1,
    title='Plain',
    description='A toy.',
    params=Params,
    outputs=Outputs,
)
FIND = WorkflowSpec(
    name='find',
    version=1,
    title='Find',
    description='A toy.',
    params=FindParams,
    outputs=FindOutputs,
)
SERIES = WorkflowSpec(
    name='series',
    version=1,
    title='Series',
    description='A toy that sums a list of runs.',
    params=SeriesParams,
    outputs=Outputs,
    tables=('runs',),
)
REPEATED = WorkflowSpec(
    name='repeated',
    version=1,
    title='Repeated',
    description='A toy of sample and transmission runs, each repeated.',
    params=RepeatedParams,
    outputs=Outputs,
    tables=('sample_runs', 'trans_runs'),
)
COLUMNS = ('sample', 'transmission', 'thickness')


class Gate:
    """Holds every reduction back until opened; open at the start."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._event.set()

    def close(self) -> None:
        self._event.clear()

    def open(self) -> None:
        self._event.set()

    def wait(self) -> None:
        assert self._event.wait(30)


class Flaky:
    """A client whose next ``fail`` submissions raise, as a lost connection does."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self.fail = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        if self.fail:
            self.fail -= 1
            raise ConnectionError('lost')
        return self._client.submit(*args, **kwargs)


class Finishing:
    """A client whose submissions return once their reductions ended."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        submitted = self._client.submit(*args, **kwargs)
        self._client.wait(list(submitted.values()))  # by key, as a batch submits
        return submitted


@contextmanager
def unreachable(
    fake: FakeFiles, method: str, refs: Collection[FileRef] = ()
) -> Iterator[None]:
    """
    While open, ``method`` of ``fake``, ``'resolve'``, ``'metadata'`` or
    ``'path'``, raises ``OSError`` for the files named in ``refs``, or, if none
    are given, at every call, also of ``'list'``: as a file source does whose
    mount is gone.
    """
    given = getattr(fake, method)

    def raising(arg: Any) -> Any:
        if not refs or arg in refs:
            raise OSError('the mount is gone')
        return given(arg)

    setattr(fake, method, raising)
    try:
        yield
    finally:
        delattr(fake, method)


class Refusing:
    """
    Definitions that refuse to save or delete the tables named ``part``, such
    as ``'header'``, or the table of the key ``part``, such as
    ``('labels', 'scan', 'header')``, refuse only to delete those named
    ``kept``, and keep the others in the definitions they wrap; ``saved``
    lists the keys saved, in order.
    """

    def __init__(self, definitions: DefinitionStore) -> None:
        self.part: str | Key | None = None
        self.kept: str | Key | None = None
        self.saved: list[Key] = []
        self._definitions = definitions

    def load[T](self, key: Key, read: Callable[[Any], T]) -> T | None:
        return self._definitions.load(key, read)

    def save(self, key: Key, data: Any) -> None:
        self._check(key)
        self._definitions.save(key, data)
        self.saved.append(key)

    def delete(self, key: Key) -> None:
        self._check(key)
        if self.kept in (key[-1], key):
            raise DefinitionWriteError(f'{key}: kept')
        self._definitions.delete(key)

    def labels(self) -> list[str]:
        return self._definitions.labels()

    def _check(self, key: Key) -> None:
        if self.part in (key[-1], key):
            raise DefinitionWriteError(f'{key}: refused')


class PairFills(BaseModel):
    sample: RunFile
    transmission: RunFile


class PairNotes(BaseModel):
    run: int
    name: str


class SampleFills(BaseModel):
    sample: RunFile


class OffsetFills(PairFills):
    offset: Referenced[Offset]


class OffsetReads(BaseModel):
    offset: Referenced[Offset]


def pair(files: pd.DataFrame) -> pd.DataFrame:
    """
    A row per sample run, keyed by run, with the sample's transmission run;
    the run and the name of the sample as notes.

    Raises ``KeyError`` for a transmission run without a sample.
    """
    transmissions = files[files['role'] == 'transmission']
    if transmissions['sample'].isna().any():
        raise KeyError('sample')
    partner = dict(zip(transmissions['sample'], transmissions.index, strict=True))
    rows = [
        {
            KEY: str(f.run),
            'run': f.run,
            'name': f.sample,
            'sample': f.Index,
            'transmission': partner.get(f.sample),
        }
        for f in files.itertuples()
        if f.role == 'sample' and not f.exclude
    ]
    columns = [KEY, 'run', 'name', 'sample', 'transmission']
    return pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)


def samples(files: pd.DataFrame) -> pd.DataFrame:
    """A row per sample run, keyed by run."""
    rows = [
        {KEY: str(f.run), 'sample': f.Index}
        for f in files.itertuples()
        if f.role == 'sample'
    ]
    return pd.DataFrame.from_records(rows, columns=[KEY, 'sample']).set_index(KEY)


def offset_by(files: pd.DataFrame, find: pd.DataFrame) -> pd.DataFrame:
    """
    The rows of :func:`pair` whose row of ``find``, a batch of :data:`FIND`,
    has an offset, with the offset found for the run that the metadata ``by``
    of the sample run names; empty if no row has one.
    """
    found = find['offset'].dropna().to_dict()
    by = {str(f.run): f.by for f in files.itertuples()}
    rows = pair(files)
    rows = rows[rows.index.isin(list(found))]
    return rows.assign(offset=[found.get(by[key]) for key in rows.index])


PAIR_READS = ('run', 'role', 'sample', 'exclude')
"""The metadata that :func:`pair` reads."""
PAIRS = RowSource(
    pair,
    fills=PairFills,
    notes=PairNotes,
    reads={'files': FilesTable(metadata=PAIR_READS)},
)
SAMPLES = RowSource(
    samples,
    fills=SampleFills,
    reads={'files': FilesTable(metadata=('run', 'role'))},
)
OFFSET_BY = RowSource(
    offset_by,
    fills=OffsetFills,
    notes=PairNotes,
    reads={'files': FilesTable(metadata=(*PAIR_READS, 'by')), 'find': OffsetReads},
)
SOURCES = {'pairs': PAIRS}
CHAINED = {'pairs': PAIRS, 'samples': SAMPLES, 'offset-by': OFFSET_BY}
"""A source of a batch of :data:`FIND`, and one that reads such a batch."""


class RunNotes(BaseModel):
    run: int
    role: str
    name: str


class RunsRead(BaseModel):
    sample: RunFile
    role: str | None
    name: str | None


class PairedNotes(BaseModel):
    name: str


def per_run(files: pd.DataFrame) -> pd.DataFrame:
    """
    A row per run, keyed by run, with its file; the run, its role and the
    name of its sample as notes.
    """
    rows = [
        {
            KEY: str(f.run),
            'run': f.run,
            'role': f.role,
            'name': f.sample,
            'sample': f.Index,
        }
        for f in files.itertuples()
    ]
    columns = [KEY, 'run', 'role', 'name', 'sample']
    return pd.DataFrame.from_records(rows, columns=columns).set_index(KEY)


def paired(runs: pd.DataFrame) -> pd.DataFrame:
    """
    A row per row of ``runs`` with the role ``sample``, with its key, its
    name and its file, and as transmission the file of the row with the role
    ``transmission`` and the same name.
    """
    role = runs['role'].fillna('')
    transmissions = runs[role == 'transmission']
    partner = dict(zip(transmissions['name'], transmissions['sample'], strict=True))
    measured = runs[role == 'sample']
    return pd.DataFrame(
        {
            'name': measured['name'],
            'sample': measured['sample'],
            'transmission': measured['name'].map(partner),
        },
        index=measured.index,
    )


def shifted(runs: pd.DataFrame, find: pd.DataFrame) -> pd.DataFrame:
    """
    The rows of :func:`paired` whose row of ``find``, a batch of :data:`FIND`,
    has an offset, with that offset.
    """
    found = find['offset'].dropna()
    rows = paired(runs)
    rows = rows[rows.index.isin(found.index)]
    return rows.assign(offset=found.reindex(rows.index))


RUNS = RowSource(
    per_run,
    fills=SampleFills,
    notes=RunNotes,
    reads={'files': FilesTable(metadata=('run', 'role', 'sample'))},
)
PAIRED = RowSource(paired, fills=PairFills, notes=PairedNotes, reads={'runs': RunsRead})
SHIFTED = RowSource(
    shifted,
    fills=OffsetFills,
    notes=PairedNotes,
    reads={'runs': RunsRead, 'find': OffsetReads},
)
FROM_RUNS = {'runs': RUNS, 'samples': SAMPLES, 'paired': PAIRED, 'shifted': SHIFTED}
"""
The sources of ADR 0016: ``runs`` makes a batch of :data:`FIND` with a row per
run, ``paired`` reads columns of that batch, and ``shifted`` reads them and an
output of a second batch of :data:`FIND`, such as one of ``samples``.
"""


class JudgedNotes(RunNotes):
    # Left out by per_run, so they are the person's.
    verdict: Literal['good', 'bad'] | None = None
    partner: RunFile | None = None  # a note without an editor


class JudgedRead(RunsRead):
    verdict: Literal['good', 'bad'] | None


class TogetherFills(BaseModel):
    runs: list[RunFile]


def together(runs: pd.DataFrame) -> pd.DataFrame:
    """
    A row per name of the sample runs of ``runs`` whose verdict is good, keyed
    by their keys joined by ``+``, with their files.
    """
    role, verdict = runs['role'].fillna(''), runs['verdict'].fillna('')
    good = runs[(role == 'sample') & (verdict == 'good')]
    groups = [rows for _, rows in good.groupby('name', sort=False)]
    return pd.DataFrame(
        {'runs': [list(rows['sample']) for rows in groups]},
        index=pd.Index(['+'.join(rows.index) for rows in groups], name=KEY),
    )


JUDGED = {
    'runs': RowSource(
        per_run,
        fills=SampleFills,
        notes=JudgedNotes,
        reads={'files': FilesTable(metadata=('run', 'role', 'sample'))},
    ),
    'paired': RowSource(
        paired,
        fills=PairFills,
        notes=PairedNotes,
        reads={'runs': RunsRead},
        shows={'verdict': Linked('runs', 'verdict', at='sample')},
    ),
    'together': RowSource(
        together,
        fills=TogetherFills,
        reads={'runs': JudgedRead},
        shows={'verdict': Linked('runs', 'verdict', at='runs')},
    ),
    'shifted': RowSource(
        shifted,
        fills=OffsetFills,
        notes=PairedNotes,
        reads={'runs': RunsRead, 'find': OffsetReads},
        shows={'verdict': Linked('find', 'verdict', at='offset')},
    ),
    'tagged': RowSource(
        paired,
        fills=PairFills,
        notes=PairedNotes,
        reads={'runs': RunsRead},
        shows={'partner': Linked('runs', 'partner', at='sample')},
    ),
}
"""
The sources of :data:`FROM_RUNS` with a verdict: ``runs`` makes a row per run
with the notes ``verdict`` and ``partner`` for a person, ``paired`` a row per
sample run, and ``together`` a row of the good sample runs of each name, a
batch of :data:`SERIES`. They show the verdict of the runs of a row
(:attr:`~ess.batch.RowSource.shows`); ``shifted`` shows that of the row whose
result its cell ``offset`` refers to, and ``tagged``, as ``paired``, shows the
partner.
"""


class SampleRead(BaseModel):
    sample: RunFile


def again(before: pd.DataFrame) -> pd.DataFrame:
    """A row per row of ``before``, with its sample."""
    return before[['sample']]


AGAIN = RowSource(again, fills=SampleFills, reads={'before': SampleRead})
READ_AGAIN = {**FROM_RUNS, 'again': AGAIN}
"""
The sources of :data:`FROM_RUNS`, and ``again``, which reads any batch with a
column ``sample``: batches of ``again`` read each other in a chain of any length.
"""
STAGED_NAMES = frozenset({STAGED.name})
"""The specs whose batches run through a stage."""

Measure = Callable[..., FileRef]


def rows(client: Client) -> pd.DataFrame:
    """
    The rows that :data:`PAIRS` makes from the files now, with an empty column
    ``thickness``: the rows of a batch whose columns are :data:`COLUMNS`.
    """
    return rows_of(client, PAIRS).assign(thickness=None)


def edit(batch: Batch, key: str, **cells: Any) -> None:
    """Set cells of the row of ``key``, ``pd.NA`` to empty one; a new key adds a row."""
    frame = batch.table()
    for column, cell in cells.items():
        frame.loc[key, column] = cell
    batch.set_table(frame)


def from_pairs(intake: Intake, spec: str, **options: Any) -> str:
    """
    A batch of ``intake`` made from the source ``pairs`` with ``options``,
    with an empty column ``thickness``, so that its columns are
    :data:`COLUMNS`; its label.
    """
    made = intake.create(
        spec, source='pairs', parameter_columns=['thickness'], **options
    )
    return made.label


def step_on(intake: Intake, label: str) -> Step:
    """
    The step of ``intake.step()`` on the batch ``label``, which follows; raises
    what that step raised.
    """
    if isinstance(done := intake.step()[label], Exception):
        raise done
    return done


class _Metadata(BaseModel):
    run: int
    role: str


def refused_metadata() -> ValidationError:
    """
    What code of an application raises that validates metadata with a run
    that is no number and without a role; said as :data:`REFUSED_METADATA`.
    """
    try:
        _Metadata.model_validate({'run': 'water'})
    except ValidationError as error:
        return error
    raise AssertionError('the metadata is valid')


REFUSED_METADATA = (
    'run must be a valid integer, unable to parse string as an integer; role is missing'
)


# A spec with a setting and an output of a group of its own: its results can
# be exported, and a batch of it has rows with status settings changed.


class ScaleParams(BaseModel):
    sample: RunFile
    factor: float = 1.0


class ScaleOutputs(BaseModel):
    offset: Offset
    total: float


SCALE = WorkflowSpec(
    name='scale',
    version=1,
    title='Scale',
    description='A toy whose offset is the sample scaled.',
    params=ScaleParams,
    outputs=ScaleOutputs,
)


def scale(params: ScaleParams) -> ScaleOutputs:
    value = read_file(params.sample) * params.factor
    return ScaleOutputs(offset=Offset(value=value), total=value)


def _offset_text(
    outputs: Mapping[str, Any], metadata: DatasetMetadata, directory: Path
) -> None:
    (directory / 'offset.txt').write_text(
        f'{metadata.name}: {outputs["offset"].value}\n{metadata.description}'
    )


OFFSET_TEXT = Writer(
    name='offset-text',
    title='Offset as text',
    description='The name, the offset and the description in offset.txt.',
    outputs=('offset',),
    write=_offset_text,
)


class NamedSampleNotes(BaseModel):
    name: str | None


def named_samples(files: pd.DataFrame) -> pd.DataFrame:
    """A row per sample run, keyed by run, with the name of its sample."""
    rows = [
        {KEY: str(f.run), 'sample': f.Index, 'name': f.sample}
        for f in files.itertuples()
        if f.role == 'sample'
    ]
    frame = pd.DataFrame.from_records(rows, columns=[KEY, 'sample', 'name'])
    return frame.set_index(KEY)


NAMED_SAMPLES = RowSource(
    named_samples,
    fills=SampleFills,
    notes=NamedSampleNotes,
    reads={'files': FilesTable(metadata=('run', 'role', 'sample'))},
)
