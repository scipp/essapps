# Batch toolbox for application developers

`ess.batch` reduces one spec for many samples: a table of rows, settings shared by all rows, and the result of each row.
This page is for someone who uses `ess.batch` from Python, or wants to understand how a batch works.
It is built on the client of `ess.apps`; [the client guide](../../../docs/developer/roles/client-authors.ipynb) explains specs, records, labels and stages.
Exporting results to SciCat ([Exports](#exports)) needs the extra `essbatch[scicat]` (scitacean).
The decisions behind it are [ADR 0012](../../../docs/developer/adr/0012-a-batch-is-a-table.md) (a batch is a template and a table), [ADR 0013](../../../docs/developer/adr/0013-follow-adds-the-rows-not-considered.md) (Follow adds the rows not seen) and [ADR 0016](../../../docs/developer/adr/0016-the-runs-are-a-batch.md) (the runs are a batch, and a row source reads tables).
The command `essbatch` (`ess.batch.cli`, see `essbatch --help`) and the page ([`web/README.md`](../src/ess/batch/web/README.md)) are two applications of this layer.
[batch-as-stream-processor.md](../../../docs/developer/batch-as-stream-processor.md) compares the parts of this layer with those of `StreamProcessor`.

## The system on one page

### Picture

Who calls whom; an arrow points from a caller to what it calls:

```mermaid
flowchart TD
    subgraph callers [" "]
        page["page: ess.batch.web"]
        command["command: essbatch"]
        notebook["notebook, test"]
    end
    subgraph layer ["batch layer"]
        intake["Intake"]
        manager["manager: BatchManager"]
        subgraph batch ["Batch"]
            settings
            table["batch table"]
        end
        step["step: auto.add, auto.reduce"]
        source["source: RowSource"]
    end
    definitions["definitions"]
    client["Client: files, records"]
    callers --> batch
    callers --> manager
    callers --> intake
    intake --> manager
    intake --> step
    intake --> source
    intake --> batch
    intake --> definitions
    manager --> batch
    manager --> definitions
    step --> batch
    batch --> definitions
    batch --> client
    source --> client
```

Not drawn: the manager finds the specs bound through the client.
`table` and `state` are functions on plain data, which any part may use.
`export` takes the results of a batch to files and to SciCat, as an export batch.

### Terms

| Term | Definition |
|---|---|
| workspace | a [workspace](../../../docs/developer/README.md) with the definitions of its batches, in one folder |
| batch | one spec reduced for many samples: a header, a template and a batch table |
| label | the name of a batch, unique in a workspace; the label of its records |
| setting | the value of a parameter for the whole batch: an item of `batch.settings` |
| result of a row | the newest record under the label with the key of the row as member |
| files table | a row per file of the file source, a column per field of metadata |
| row source | the application's code that makes rows from the tables it reads (a `RowSource`) |
| batch read | a batch whose columns and outputs a row source reads |
| batch of the runs | a batch whose row source reads the files table and makes a row per run |
| source columns | the parameters that the row source of a batch fills: `batch.source_columns` |
| complete, incomplete | a row of a source with, or without, a value in each source column |
| seen, `seen_keys` | the keys of its source that a batch has added, left out, or held |
| Follow, a batch that follows | a step every few seconds on each such batch: add new rows, reduce them |
| export | the result of a row taken out of the workspace: files in a folder, or a dataset in the catalogue |
| export method | where an export goes: `files` or `catalogue` |
| export spec | a spec that the batch layer makes per export method for a spec whose results can be exported |
| export batch | a batch of an export spec; a row per result of the batch read |

The value and the request of a row are defined in [The request of a row](#the-request-of-a-row); its status in [The state of a row](#the-state-of-a-row-and-the-rules-over-it).
The status `incomplete` of a row of the batch table covers any problem, not only an incomplete row of the source.

`manager.create` and `intake.create` return the `Batch`, and `manager.batch(label)` returns it again.
Every other method that refers to a batch accepts its label.

### The batch table

The batch table of the example below, as `batch.table()` returns it:

```python
#        name      run        transmission  thickness
# key
# 60339  water     run:60339  run:60305     <NA>
# 60340  sample A  run:60340  run:60306     2.0
```

| Part | What it is |
|---|---|
| the index, `key` | text, unique in the table; the member of the records of the row |
| a parameter column | named as a parameter of the spec, with its dtype; `batch.parameter_columns` |
| a note column | any other column, such as `name`; never part of a request |
| a cell | plain data, such as `'run:60339'`, `2.0`, `['run:1', 'run:2']`, or empty |

A batch table holds no results.
The results are records, joined to the rows by key where they are shown or exported.
Any other table is named with what it is of, such as "the rows of a source".

### Errors

The batch layer raises `ValueError` for a request it rejects, `KeyError` for a label that no batch has or a key that no row has, and `DefinitionWriteError` if the definitions cannot be written.
`Batch.state` and `Batch.reduce` raise `SubmitError` of `ess.apps` when the workspace rejects the settings or a row.

## One example followed through

An afternoon at LoKI.
The spec `loki-iofq` has, among others, the parameters `run` and `transmission` (files) and `thickness: float = 1.0`.
The application registers two row sources ([Writing a row source](#writing-a-row-source)).
`runs` reads the files table and makes a row per run, with its role, its sample and its can as notes.
`measured-runs` reads the batch of the runs and makes a row per sample run, with the transmission run of its sample.

**1. The batch of the runs, then a batch of I(Q) that reads it.** The transmission runs 60305 to 60307 and the sample runs 60337 to 60340 are listed.

```python
intake = Intake(manager, sources={'runs': RUNS, 'measured-runs': MEASURED_RUNS})
runs = intake.create('loki-run-summary', title='Runs', source='runs',
                     label='runs', follow=True)
runs.table()
#        run        role          sample    can
# key
# 60305  run:60305  transmission  water     <NA>
# ...
# 60307  run:60307  transmission  sample A  <NA>
# 60337  run:60337  sample        water     <NA>
# ...
# 60340  run:60340  sample        sample A  <NA>
intake.rows_of('measured-runs', upstream={'runs': 'runs'})   # what the source makes now
#        name      run          transmission
# key
# 60337  water     [run:60337]  run:60305
# ...
# 60340  sample A  [run:60340]  run:60307
batch = intake.create('loki-iofq', title='Afternoon', source='measured-runs',
                      upstream={'runs': 'runs'}, choose=Range(first='60339'),
                      label='afternoon', follow=True)
```

The spec of the batch of the runs reads one run: `loki-run-summary` returns what the file states about the run, such as its start time and the temperature of the sample, the events of each detector bank, and the events over the run.
It shares the queue of the workspace with every other batch, so it has to be cheap.
`upstream` gives the label of each batch that the source reads, by its name in `reads` of the source.
`intake.create` lists the source once and passes the complete rows to `choose`; `Range(first='60339')` picks those from 60339 on.
On disk: `header.json`, `settings.json`, `table.json` with rows 60339 and 60340, and `source.json` with `seen_keys` = 60337 to 60340, `"follows": true` and `"upstream": {"runs": "runs"}`.
Rows 60337 and 60338 are seen and not in the batch table, so Follow never adds them.
A row that is incomplete when the batch is made, such as a sample run whose transmission run is not listed yet, is not seen: Follow adds it once it is complete.

**2. A person edits a cell and reduces.**

```python
table = batch.table()                 # a copy of the batch table; later: manager.batch('afternoon')
table.loc['60340', 'transmission'] = 'run:60306'
batch.set_table(table)
batch.reduce(['60339', '60340'])      # {key: Record}
```

`table.json` is written again. The records are in the store under the label, with members `60339` and `60340`.

**3. A setting becomes a column.**

```python
batch.settings = {**batch.settings, 'thickness': 1.5}
batch.make_column('thickness')        # empty cells; every row uses 1.5, no request changes
table = batch.table()
table.loc['60340', 'thickness'] = 2.0
batch.set_table(table)                # row 60340 is outdated; 60339 still uses 1.5
```

Rows 60339 and 60340 were reduced in step 2 with the default 1.0, so after the assignment both have status `settings changed`.
`make_column` changes no status.
After `set_table`, row 60340 has status `outdated`, since its cell 2.0 differs from its result. Row 60339 stays `settings changed`.
`settings.json` holds `thickness: 1.5`, and a row added later uses 1.5 until its cell is set.
`batch.set_table(table.drop(columns='thickness'))` drops the column, and every row uses 1.5 again.

**4. Follow adds a row once its transmission run is listed.** The page calls `intake.step()` every few seconds.
A step steps `runs` before `afternoon`, so a run listed gets its row in `runs` first, and `measured-runs` reads that row in the same step.

| | What happens | Batch table of `afternoon` | `seen_keys` of `afternoon` |
|---|---|---|---|
| a | sample run 60341 is listed; its transmission run is not | unchanged; `done.incomplete == ('60341',)` | unchanged |
| b | transmission run 60342 is listed | 60341 is added and reduced | + 60341 |
| c | a person removes row 60340 | 60339, 60341 | unchanged, so 60340 is not added again |
| d | the transmission of sample 60339 is measured again | unchanged: row 60339 keeps its cell | unchanged |
| e | run 60343 of water is listed without a role | unchanged | unchanged |
| f | a person sets the role of 60343 in `runs` to `sample` | 60343 is added and reduced | + 60343 |

```python
done = intake.step()['afternoon']   # by label: a Step, or the exception it raised
done.incomplete              # the keys of the incomplete rows
done.submit_errors           # why rows of this step were rejected, by key
done.records                 # the records of the rows reduced, by key
```

In step b, `table.json` is written first, then `source.json`.
In step f, the edit reaches the row that `measured-runs` makes later.
An edit in `runs` changes no row that `afternoon` has.

**5. A restart.** The process stops; sample run 60345 and its transmission run arrive meanwhile.

```python
manager = BatchManager(client, definitions=definitions)
intake = Intake(manager, sources={'runs': RUNS, 'measured-runs': MEASURED_RUNS})
intake.following             # ('runs', 'afternoon')
intake.step()                # runs adds both runs; afternoon adds 60345 and reduces it
```

The results are read from the records, so no row is reduced twice.

**6. The next batch.** In the evening a person wants the runs from 60400 on in a batch of their own.
They stop Follow on the afternoon, and make the next batch from the source, with the settings of the afternoon, and with Follow:

```python
intake.stop('afternoon')
evening = intake.create('loki-iofq', title='Evening', source='measured-runs',
                        upstream={'runs': 'runs'}, choose=Range(first='60400'),
                        settings=manager.batch('afternoon').settings, label='evening',
                        follow=True)
```

No row moves between batches.
`afternoon` keeps its rows, also those from 60400 on that it added before, until a person removes them.
`intake.follow('afternoon')` would let it follow again, next to `evening`. Its next step would add every complete row that it has not seen, also those that `evening` added, and from then on both batches would reduce each new run.
For a batch of only the rows that arrive from now on, pass `choose=Range(later=True)`.
Every row complete now is then seen, and none is reduced again.

## Writing a row source

A row source is a function that makes rows, the tables that it reads, and the models of its columns.
The source `runs` of the example reads the files table:

```python
from ess.batch import FilesTable, RowSource
from ess.spec import RunFile, TransmissionRunFile

class RunFills(BaseModel):
    run: RunFile

class RunNotes(BaseModel):
    role: str | None
    sample: str | None
    can: str | None

def per_run(files: pd.DataFrame) -> pd.DataFrame:
    # files: a row per file, and a column per field of metadata
    #            run    role          sample  can
    # file
    # run:60305  60305  transmission  water   None
    # run:60339  60339  sample        water   None
    rows = pd.DataFrame(
        {'run': files.index, 'role': files['role'], 'sample': files['sample'],
         'can': files['can'].map(lambda can: None if can is None else str(can))},
        index=files.index,
    )
    return rows.set_axis(files['run'].map(str)).rename_axis('key')
    #        run        role          sample  can
    # key
    # 60305  run:60305  transmission  water   None
    # 60339  run:60339  sample        water   None

READ_OF_A_FILE = ('run', 'role', 'sample', 'can')   # the fields of metadata, each a column

RUNS = RowSource(
    per_run,
    fills=RunFills,
    notes=RunNotes,
    reads={'files': FilesTable(metadata=READ_OF_A_FILE)},
)
```

- `reads` states each table that the function receives, as the keyword argument of that name. `RowSource` rejects a function whose parameters are other names.
- A `FilesTable` is the files table. Its index is the file as a cell holds it, such as `'run:60339'`.
- The files table has a column per field of `metadata`, and no other. A cell is `None` where a file lacks the field.
- `selector` of a `FilesTable`, such as `Selector(role='sample')`, picks the files that are rows; raw files if not given.
- Each field of `fills` is a source column: here `run`. A row is complete once it has a value in each, and Follow adds it only then.
- A field of `fills` is not typed `| None`: a cell may be empty until its value exists, so `RowSource` rejects `| None` there.
- Each field of `notes` is a note column, here `role`, `sample` and `can`, never part of a request. `notes` may be left out. The note column `name`, if any, names the row on the page and in an exported dataset.
- The index is the key, as text. A number as key is rejected: write `str(run)`.
- The columns are the fields of `fills` and `notes`. A column without a field is rejected.
- A field of `fills` without a column is an empty column, so each row is incomplete.
- A field of `notes` without a column is a note of the person, such as a verdict on a run in the batch "Runs". A batch made from the source has its column, empty in each row added, for a person to fill in, such as by choosing the verdict on the page. `intake.changed_rows` does not compare it, and a replace does not change it ([Follow](#follow)). A note column that the function returns is the source's, also where its cells are empty.
- Each column has the dtype of its field ([Cells and their dtypes](#cells-and-their-dtypes)). A cell of another type is rejected, not converted: write `str(can)` for a can that the metadata states as a number. A model whose field no column can hold is rejected when the `RowSource` is made.
- `description` tells a person what a row is and how the source pairs the files, such as which transmission run a sample run gets when several fit. A person cannot read the code to check a pairing; `essbatch sources` prints it.

A source can fill a spec if each field of `fills` is a parameter of the same name whose type it can fill, and no field of `notes` has the name of a parameter.
`intake.create` names each column that does not fit, and whether its name or its type is the problem.
`ess.batch.source.unfit(source, spec)` returns the same reasons.

| Field of `fills` | Parameter | Fits |
|---|---|---|
| `Referenced[IofQ]` | `Referenced[IofQ]`, `IofQ \| Referenced[IofQ]` | yes: an output of `IofQ` fits |
| `Referenced[IofQ]` | `Referenced[SubtractedIofQ]`, `float` | no |
| `RunFile` | `TransmissionRunFile` | yes: a run without a role fits every role |
| `SampleRunFile` | `TransmissionRunFile` | no: another role |
| `MaskFile` | `RunFile` | no: another kind |
| `float` | `float`, `float \| None`, `Annotated[float, Field(gt=0)]` | yes: the same type |
| `float` | `int` | no |

A file column fits a file parameter if a form offers a file with the column's metadata for the parameter (`ess.apps.files.offered`).
A column of any other type fits a parameter of the same type, with `| None` on the parameter left aside: a source may fill a thickness that it reads from the metadata of a file.
A note named as a parameter does not fill it: rename the note.

### Reading a batch

A model in `reads` states what the function receives of a batch: a column per field.
The source `measured-runs` of the example reads the batch of the runs:

```python
class RunsRead(BaseModel):
    run: RunFile
    role: str | None
    sample: str | None

class IofQFills(BaseModel):
    run: list[RunFile]
    transmission: TransmissionRunFile

class MeasuredNotes(BaseModel):
    name: str | None

def pair_by_sample(runs: pd.DataFrame) -> pd.DataFrame:
    # runs: every row of the batch read, by key
    #        run        role          sample
    # key
    # 60305  run:60305  transmission  water
    # 60339  run:60339  sample        water
    role = runs['role'].fillna('')
    transmissions = runs[role == 'transmission']
    transmission = dict(zip(transmissions['sample'], transmissions['run']))
    samples = runs[role == 'sample']
    return pd.DataFrame(
        {'name': samples['sample'], 'run': samples['run'].map(lambda run: [run]),
         'transmission': samples['sample'].map(transmission)},   # empty if none is listed
        index=samples.index,
    )
    #        name   run          transmission
    # key
    # 60339  water  [run:60339]  run:60305

MEASURED_RUNS = RowSource(
    pair_by_sample,
    fills=IofQFills,
    notes=MeasuredNotes,
    reads={'runs': RunsRead},
)
```

- Of a batch, the function receives every row of its batch table with its cells now, by key.
- A field of the model typed `Referenced[T]` reads an output of the batch (below). Any other field reads the column of that name of the batch table, with the dtype of the field.
- A batch whose batch table lacks a column read cannot be read: `intake.create` raises and names the column. A cell that does not fit its field raises `ValueError` naming the row and the column.
- A field with a default, such as `name: str | None = None`, reads its column if the batch table has it. Where it has none, each cell holds the default and the batch can be read.
- Which batch is read under each name is chosen when a batch is made from the source ([From a row source](#from-a-row-source)).

A person edits a note cell of the batch of the runs on the page, with the editor of its field in `notes`, such as the role of a run tagged wrongly.
The edit reaches the rows that a source makes from the batch later.
It changes no row that a batch table has: a person replaces such a row to take the edit ([Follow](#follow)).
A source that makes a row per row of the batch of the runs, such as `measured-runs`, makes no row for a run whose row a person removed there.

A field typed `Referenced[T]`, with no union and no `| None`, reads an output of the batch: its cell refers to that output of the result of the row, such as `'r1.iofq'`.
The cell is empty until the row has status `done`.
A source that reads the results of other statuses wraps its model in `FromBatch`: `reads={'results': FromBatch(ResultsRead, statuses=('done', 'settings changed'))}`.
The source can read a batch of a spec that has exactly one whole output whose type fits each such field.
A spec with no such output, or with several, cannot be read, and `intake.create` raises.
If two outputs fit, give one of them a type of its own, as `loki-subtract` gives its output the type `SubtractedIofQ`.
LoKI's source of a batch of `loki-subtract`, shortened to runs without sequences, reads the batch of the runs and a batch of I(Q):

```python
class CansRead(BaseModel):
    can: str | None

class IofQRead(BaseModel):
    iofq: Referenced[IofQ]
    role: str | None

class SubtractedFills(BaseModel):
    sample: Referenced[IofQ]
    background: Referenced[IofQ]

class SubtractedNotes(BaseModel):
    can: str | None

def subtracted(runs: pd.DataFrame, iofq: pd.DataFrame) -> pd.DataFrame:
    # runs:          iofq:
    #        can            iofq     role
    # key            key
    # 70001  <NA>    70001  r1.iofq  background
    # 70004  70001   70004  r4.iofq  sample
    # 70005  70001   70005  <NA>     sample       # not done yet
    done = iofq['iofq'].dropna()
    samples = iofq[(iofq['role'].fillna('') == 'sample') & iofq.index.isin(done.index)]
    can = runs['can'].reindex(samples.index)
    return pd.DataFrame(
        {'can': can, 'sample': samples['iofq'],
         'background': can.map(done)},   # empty until the can is done
        index=samples.index,
    )
    #        can    sample   background
    # key
    # 70004  70001  r4.iofq  r1.iofq

SUBTRACTED = RowSource(
    subtracted,
    fills=SubtractedFills,
    notes=SubtractedNotes,
    reads={'runs': CansRead, 'iofq': IofQRead},
)
```

- A sample whose row of I(Q), or that of its can, is not done yet leaves a source column empty, or is left out. Either way Follow adds its row once it is complete.
- The function joins the rows of the tables it reads by key. So a batch read must be keyed as the function expects: `subtracted` finds the can of a row of I(Q) by its key in the batch of the runs. A row keyed otherwise finds no can and stays incomplete.

### Showing a column of a batch read

A column belongs in a batch if code that reads the batch reads it: a row function, the request, an export, the name of a row.
A value that only a person reads, such as the verdict on a run, is a note of one batch, its home, and other batches show it through links.
LoKI's `verdict` is a note of "Runs", and the page of a batch of I(Q) shows it beside the rows:

```python
from ess.batch import Linked

MEASURED_RUNS = RowSource(
    pair_by_sample,
    fills=IofQFills,
    notes=MeasuredNotes,
    reads={'runs': RunsRead},
    shows={'verdict': Linked('runs', 'verdict', at='run')},
)
```

A *link* goes from a row to a row of another batch, through a parameter cell of the first row.
It is read from the cells now and not stored:

| The cell at `at` refers to | It links to |
|---|---|
| a file, such as `run:60337` | each row of the batch read that refers to the file in a parameter cell |
| an output, such as `r21.iofq` | the row whose result it is |

On the side of the batch read, any parameter cell counts: a file links to each row that holds it, in whichever parameter.
So if a row of the batch read holds `run:60337` as its sample and another row holds it as its transmission, a cell `run:60337` links to both rows.

`Linked(read, column, at)` shows the column `column` of the batch read as `read`, through the cell at `at`, a field of `fills`.
A cell of the column shown depends on the rows linked through `at`:

| Rows linked | The cell | Edited |
|---|---|---|
| one, such as I(Q) 60337 → Runs 60337 | its value | with the editor of the note; written to the home |
| several of one value | the value | no |
| several of different values | `good (1), bad (1)` | no |
| none | empty | no |

- The column is no column of the batch table: `batch.table()`, the table file, `essbatch show` and `intake.changed_rows` do not have it, and a row function cannot return it.
- A link follows the cell: a person who edits `run` of a row changes what the row shows. The key of a row plays no part, so a combined row keyed `60337-60338` links to Runs 60337 and 60338.
- An edit written to the home reaches the sources that read the home, as an edit there does: a verdict set on the page of I(Q) changes the rows that `combined` makes.
- `RowSource` rejects a column shown with the name of a field of `fills` or `notes`, a `read` that is no batch of `reads`, and an `at` that is no field of `fills` or holds neither files nor outputs.
- A home that was removed or cannot be loaded, or whose batch table lacks the column (such as one made before the note existed), shows empty cells that are not edited.
- `ess.batch.lineage.linked_values(manager, label, homes(intake, label))` returns the key and value of each row linked, by column shown and row.

### A row function without a workspace

A row function is a function of frames, so a test calls it without a workspace.
`files_table` makes the files table, and `read_of` what the function receives of a batch table:

```python
files = files_table({FileRef(file='run:60339'): {'run': 60339, 'role': 'sample'}},
                    READ_OF_A_FILE)
runs = read_of(RunsRead, per_run(files))
pair_by_sample(runs=runs)
iofq = read_of(IofQRead, iofq_table, outputs_read(IofQRead, IOFQ), done={'70001': 'r1'})
```

`iofq_table` is a batch table of I(Q). `done` holds the ID of the result of each row with status `done`, by key; the other rows have an empty output cell.
`rows_of(client, MEASURED_RUNS, {'runs': runs})` also types the rows and checks them against the models, as a step does. It lists the files through `client` for each files table read.

## Cells and their dtypes

`table.dtypes(spec.params)` returns the dtype of each parameter column:

| The parameter accepts | dtype | A cell |
|---|---|---|
| a file, an output, a file or an output; text, a `Literal` or an enum of text, a time, a date | `string` | `'run:60339'` |
| a number | `Float64` | `2.0` |
| a whole number | `Int64` | `3` |
| a truth value | `boolean` | `True` |
| a list, a group, a value or an output, anything else | `object` | `['run:1', 'run:2']` |

A spec with a parameter that accepts text or an output makes `dtypes` raise `ValueError`, since a cell cannot tell the two apart.
`set_table` raises `ValueError` for a cell of another kind than its column, naming the key and the column.

`as_request` converts a cell at a parameter that accepts:

```python
# a file
'run:60339'      -> FileRef(file='run:60339')
60339            -> FileRef(file='run:60339')        # a whole number is a run
# an output
'r17.centre'     -> OutputRef(record='r17', output='centre')
'r18.slices[2]'  -> OutputRef(record='r18', output='slices', key='2')
# a file or an output: text with a kind ([a-z]+:) is a file, other text an output
# a list of these: each element
# anything else, a file inside a group too: the cell as it is
```

`cell_of` is the inverse.

## The request of a row

The value of a parameter for a row:

```mermaid
flowchart TD
    source{"the source fills it?"}
    filled{"the cell holds a value?"}
    column{"a column whose cell holds a value?"}
    setting{"the batch has a setting?"}
    source -- yes --> filled
    source -- no --> column
    filled -- yes --> cell["the cell"]
    filled -- no --> missing["none: the row is incomplete"]
    column -- yes --> cell
    column -- no --> setting
    setting -- yes --> given["the setting"]
    setting -- no --> default["the default, or None if it accepts None; else none"]
```

As a function:

```python
def value(batch, key, p):                 # the value of parameter p for the row `key`
    table = batch.table()
    if p in table.columns and not empty(table.loc[key, p]):
        return table.loc[key, p]          # the row's own value
    if p in batch.source_columns:
        return MISSING                    # the row is incomplete
    if p in batch.settings:
        return batch.settings[p]          # the setting
    return default(p)                     # of the spec; None if p accepts None; else MISSING
```

The request of a row is the spec with `value(batch, key, p)` for each parameter `p`.
In [the batch table](#the-batch-table) with `batch.settings == {'thickness': 1.5, ...}`, row 60339 is reduced with thickness 1.5 and row 60340 with 2.0.
A parameter column without a value (`MISSING`) is the problem `empty` of the row: the row is incomplete, and is not reduced.
A required parameter without a column, a setting or a default makes the workspace reject the settings: `batch.state` raises `SubmitError`, and no row can run.
A row added by hand before its transmission run is listed has an empty cell at `transmission`. Without the second branch, it would be reduced with the transmission run of another sample, from the settings.
A table has no word for `None`: an empty cell has the value `None` only by the last branch.

```python
batch.settings = {'thickness': 2.0, 'q': {...}}  # one setting per parameter
batch.settings = {'thickness': -1.0}              # SubmitError: the spec rejects it; nothing is stored
batch.make_column('thickness')                    # rows may set their own; no cell is filled, the setting stays
table = batch.table(); table.loc['60340', 'thickness'] = 1.5; batch.set_table(table)
batch.cells(['60339', '60340'])                   # {'60339': {..., 'thickness': 2.0}, '60340': {..., 'thickness': 1.5}}
batch.values('thickness')                         # {'60339': 2.0, '60340': 1.5}: each value, by its first row
batch.make_setting('thickness')                   # ValueError: the rows use different values
batch.make_setting('thickness', '60340')          # the column goes; the setting is 1.5
```

A batch made from a row source stores its source columns as the `blanks` of `settings.json`.
So `manager.batch(label)` reads them without the row source.
The batch table has a column for each, and a setting there is never read:

```python
batch.set_table(table.drop(columns='transmission'))  # ValueError: the table must have the column
batch.make_setting('transmission')                   # ValueError, as set_table
batch.settings = {'transmission': 'run:60305'}       # ValueError: the source of the batch fills it
batch.settable(settings)                             # settings without the values at batch.source_columns
```

## The state of a row and the rules over it

`batch.state(keys=None, *, compare=True)` returns a `RowState` per row.
It is read from the records at each call; no state is stored in the definitions.
Its `status` is one of `running`, `incomplete`, `ready`, `done`, `settings changed`, `outdated`, `failed`, `cancelled` or `cleared`, as the page, a written table file and the command show it.
A row with status `settings changed` has a completed result, as a row with status `done`, and is plotted and downloaded as one.
A row with status `cleared` has a completed result whose outputs are cleared (below), so it has nothing to plot or download.
So code that wants the rows with outputs to read checks `record_status` and `cleared`, not `status`.

What moves a row from one status to another:

```mermaid
stateDiagram-v2
    [*] --> incomplete: a row added with a problem
    [*] --> ready: a row added without one
    incomplete --> ready: its problems gone
    ready --> running: reduce
    running --> done: the record completed
    running --> failed: the record failed
    running --> cancelled: cancel
    state "settings changed" as settings_changed
    state "with a result" as result {
        done --> settings_changed: a setting that it uses changed
        done --> outdated: a cell given another value
        settings_changed --> outdated: a cell given another value
        done --> cleared: clear
        failed
        cancelled
    }
    result --> running: reduce again
    result --> incomplete: a problem
```

A problem is any of `RowState.problems`: a value missing, such as an empty cell of a source column, a cell that the workspace rejects, or a record referenced by a cell that failed, was cancelled, or is cleared.
A cleared record is a problem only of a row that would be reduced (below).
A setting outside the columns that refers to such a record is a problem of the settings, not of each row: `batch.shown()` returns it once, without a key, and `batch.reduce` refuses with it.
The workspace rejects a cell that refers to a file that the file source does not know, or cannot read now: it raised `OSError`, as when a mount is gone or a catalogue timed out.
Only the rows that refer to that file have the problem, and the reason names the file.
A row with a result resolves only the cells that differ from its result's request, so a `done` row keeps its status while its file cannot be read.
A rejection is not stored, so the next state resolves the cell again, and the problem goes once the file can be read.
A row with a problem has status `incomplete` unless it is `running`, also when it has a result, as a `done` row whose source-column cell is emptied. The arrow from the box stands for these.

The rules, such as `left_to_reduce` and `not_reduced`, are functions from the states to keys, in `ess.batch.state`.
A change of settings applies to the rows not reduced yet.
A `done` row that uses the setting, also at a column where its cell is empty, gets status `settings changed`.
A change of a cell applies to its row: it gets status `outdated`.
Which cells are empty is read from the batch table now, so a row whose cell was emptied after it was reduced counts the value it then uses as a setting.
A person reduces `left_to_reduce`, or chooses the rows.
The page and the command choose with `to_reduce`.

### A newer result of a record that a row reads

A cell refers to a record, not to a row of another batch, so it keeps referring to that record when that row is reduced again.
`RowState.newer` lists each reference of the row whose record has a newer result: the newest record of its label and member is another one, completed and with its outputs.
A newest record that is running, failed or cancelled, or whose outputs are cleared, is not listed. A record without a label or member has none.
The references are those in the cells and in the settings outside the columns, which every row lists since every row uses them.
A newer result is not a problem and changes no status: the row is reduced, followed and exported as before.
`frames.with_results`, and so `essbatch show`, writes it in the column `newer`:

```
background: row 70001 of iofq has a newer result 9f3a...
```

To read the newer result, set the cell to it, or the setting with `--set` (below).
In a batch made from a source, replace the row as the source makes it now ([Follow](#follow)).

### Clearing outputs

Clearing frees the disk space of stored outputs, which a reduction computes again from the raw files.
What is exported is not cleared: `batch.clear`, `manager.clear` and `manager.remove(label, clear=True)` skip the records of an export spec, also of one no longer bound, whose outputs are the PID of a dataset or the folder of the files written ([Exports](#exports)).
Removing an export batch to files deletes those files.
`batch.clear(keys=None)` deletes the outputs of every record of the rows `keys`, or of every member of the batch, also of older records and of members no longer rows (`ess.apps.Client.clear`):

```python
batch.clear(['60339'])     # the row 60339 gets status cleared
batch.reduce(left_to_reduce(batch.state()))  # a new record computes its outputs again
batch.clear(['nope'])      # KeyError: the batch has no row nope
```

A cleared record keeps its request, its status and its provenance.
A failed or cancelled row that is cleared keeps its status `failed` or `cancelled`.

A cell that refers to a cleared record keeps referring to it: nothing points it to a new result.
The problem says what to do, by whether the batch of the record holds a newer result of the row with outputs:

```
mask: its outputs are cleared; reduce the batch masks again, then set mask to the new result
mask: its outputs are cleared; the batch masks has a newer result, set mask to it
```

On the command line, `essbatch reduce -l LABEL --set mask=RECORD.OUTPUT --remaining --settings-changed` sets the setting `mask` to the new result and reduces the rows that use it.
The problem is one of a row that would be reduced: without a result, or with one that failed, was cancelled, is cleared, or is `outdated`.
A `done` row stays `done`: its outputs were computed and are still there.
So clearing the masks leaves every `done` I(Q) row `done`, and a row that is reduced again has the problem.
A cell edited to refer to a cleared record makes its row `outdated`, so that row has the problem.

The workspace refuses a clear, and clears nothing, while a record is running or something else reads it.
The error names rows by key and batches by title:

```
row 1 of Find is still running
row 1 of Find is read by row 2 of Reduce, which is still running
row 1 of Find is read by the open stage of Reduce
```

A staged batch releases a stage that it opened for a submit the workspace rejected, so that such a stage reads nothing.

## The batches of a workspace

```python
manager = BatchManager(client, definitions=FolderDefinitions(folder),
                       settings={'loki-iofq': {...}},   # the first settings of a batch, by spec
                       staged=('loki-iofq',))           # the specs that run through a stage
batch = manager.create('loki-iofq', title='Water', table=table)   # the Batch
label = batch.label        # the time of making if not given
manager.headers()          # {label: Header(title, description)}
manager.batch(label)       # the one Batch of the label, read from the definitions at the first call
manager.change(label, title='Water, second try')
manager.remove(label)      # every file of the label goes; the records stay
manager.remove(label, clear=True)  # and first the outputs of its records are cleared
manager.clear()            # the outputs of every record of the workspace, of removed batches too
```

`Intake.create` passes `source_columns=` to `manager.create`. Code that makes a batch from a batch table of its own, or from a table file, leaves it out.
A `Batch` made in code, `Batch(client, spec, label=..., settings=..., table=...)`, is the same class without definitions: it stores nothing.

### From a row source

An `Intake` holds the manager and the row sources, by name, and brings rows of a source into a batch:

```python
intake = Intake(manager, sources={'runs': RUNS, 'measured-runs': MEASURED_RUNS,
                                  'subtracted': SUBTRACTED})
runs = intake.create('loki-run-summary', title='Runs', source='runs', label='runs')
batch = intake.create('loki-iofq', title='Afternoon', source='measured-runs',
                      upstream={'runs': 'runs'}, choose=Range(first='60339'),
                      parameter_columns=['thickness'])
intake.rows_of('measured-runs', {'runs': 'runs'})    # what the source makes now
intake.marked('measured-runs', Range(first='60339'), {'runs': 'runs'})
                                         # rows_of, with columns incomplete and taken
intake.create(..., choose=Range(later=True), follow=True)
                                         # no row now: Follow adds the rows that arrive later
intake.row_source(batch.label)           # 'measured-runs'; None for a batch made without a source: it cannot follow
subtract = intake.create('loki-subtract', title='Subtracted', source='subtracted',
                         upstream={'runs': 'runs', 'iofq': batch.label})
intake.upstream(subtract.label)          # {'runs': 'runs', 'iofq': batch.label}; {} for a batch whose source reads none
```

`upstream` holds the label of each batch that the source reads, by its name in `reads`.
`intake.create` raises `ValueError`, and makes nothing, if `upstream` does not fit the source ([Reading a batch](#reading-a-batch)).
The batch stores `upstream`, and every later listing of its source reads those batches as they are then.
If a batch read is removed, every listing of the source raises `ValueError` naming it.

## Follow

The life of a batch made from a source:

```mermaid
stateDiagram-v2
    follows: follows
    still: does not follow
    [*] --> still: create(...)
    [*] --> follows: intake.create(..., follow=True)
    still --> follows: intake.follow(label)
    follows --> still: intake.stop(label)
    still --> removed: remove()
    follows --> removed: remove()
```

```python
intake.create(..., source='measured-runs', follow=True)  # follows, next to the batches that follow
intake.following              # the labels of the batches that follow, in the order of a step
intake.stop(label)            # this batch follows no more
intake.follow(label)          # this batch follows too
done = intake.step()          # by label: a Step, or the exception that its step raised
done[label].submit_errors     # why rows were rejected, by key; they do not hold back the others
intake.available_rows(label)  # the rows of the source that the batch table lacks, with a boolean column `incomplete`
intake.add_rows(label, keys)  # add these rows as the source makes them now, also seen ones; then mark them seen
intake.changed_rows(label)    # the rows of the batch table that the source now makes with other cells, with a column `changed`
intake.add_rows(label, keys, replace=True)  # set the cells of these rows at the columns that the source makes
```

Any number of batches follow.
`intake.step()` steps them in the order of `intake.following`: a batch after every batch that its source reads (its `upstream`), else by label.
A step that raises does not keep the next batch from its step.
Two batches that follow the same source each add and reduce every new run.

A person replaces a row that the source would make differently now, as after a person names another can in the batch of the runs, or after a result that the row reads is reduced again.
`replace=True` sets the cells at the columns of the batch table that the source makes, and keeps the others, such as a thickness or a note of the person ([Writing a row source](#writing-a-row-source)).
A row of the batch of the runs that is replaced takes the metadata that the file source lists now. An edit of a note that the source makes, such as a role, is lost.
A row whose cells changed has status `outdated`: `left_to_reduce` lists it, and a step does not reduce it.

A step is `auto.add(batch, given, seen_keys)`, then `auto.reduce`, with `given` every row the source makes now. As code:

```python
# auto.add
table = batch.table()
new, incomplete = added(table, given, batch.source_columns, seen_keys)
batch.set_table(pd.concat([table, new]))               # only the columns of the batch table
seen_keys |= set(new.index) | (set(given.index) & set(table.index))
# auto.reduce
candidates = not_reduced(batch.state(compare=False))   # ready as given, no result
batch.reduce(not_reduced(batch.state(candidates)))
```

`Intake` stores `seen_keys` between the two. If `auto.reduce` raises, the rows added are seen all the same.
If the definitions reject `source.json`, the step raises that and reduces nothing; the next step reduces the rows added.

One step of Follow, from the timer to `seen_keys` stored:

```mermaid
sequenceDiagram
    participant timer as timer: Pages.tick
    participant intake as intake: Intake
    participant auto as auto
    participant source as source: RowSource
    participant batch as Batch
    participant definitions
    timer->>intake: step()
    loop each batch that follows, in the order of intake.following
        intake->>definitions: read source.json: the source, seen_keys, upstream
        opt the source reads a batch
            Note over intake: read_of: every row of each batch read, a cell per field of its model
        end
        intake->>source: rows_of(client, source, read)
        Note over source: lists the files, if it reads the files table
        source-->>intake: given: every row the source makes now
        intake->>auto: add(batch, given, seen_keys)
        auto->>batch: table()
        Note over auto: new: not seen, not in the batch table, complete. Incomplete: not complete yet.
        opt rows are new
            auto->>batch: set_table(table + new)
            batch->>definitions: write table.json
        end
        auto-->>intake: Added: keys, seen_keys, incomplete
        intake->>definitions: write source.json: seen, if it changed
        intake->>auto: reduce(batch, added)
        auto->>batch: reduce(rows ready and without a result)
        auto-->>intake: Step: added, seen_keys, submit_errors, incomplete, records
    end
    intake-->>timer: by label: Step, or the exception
```

A removed row stays away: its key is seen, and only `intake.add_rows` brings it back.
A step reduces a row once: a row that has a result, also a failed, cancelled or outdated one, is left to a person.

A source whose row grows, such as the runs of a sample so far, gives the grown list a new key:

```
after run 2:  si@2      runs=[2]
after run 4:  si@2,4    runs=[2, 4]
after run 3:  si@2,3,4  runs=[2, 3, 4]   # listed after run 4: a new key too
```

Each list is a new row, which a step adds and reduces. The earlier rows keep their results.
The key names the whole list, since a step adds a row only under a key that is not seen.

`auto.step(batch, rows_of(client, source, read), seen_keys)` runs the same step on a `Batch` made in code, with `seen_keys` in memory: give the next step `done.seen_keys`.
A batch of the manager persists what it submits. A `Batch` made in code for `auto.step` needs `persist=True`, since nothing releases its records.
The batch layer has no timer: the page's server (`every` of `ess.batch.web.api`) and `essbatch follow` (`cli.follow`) call `intake.step()`.

## Table files

A table file (`.csv`, `.tsv`, `.xlsx`) is a batch table as text, with the key as column `key`:

```
key,run,thickness,binning,name
60339,run:60339,1.5,"{""bins"":4}",water
60340,run:60340,,,NA
```

- `table.write_table(table, path)` writes a table file, and `table.read_table(path, spec.params)` reads it as a batch table. `table.read_text(path)` reads a table file as text, without a spec.
- A list or a group is written as JSON text. A cell that is not JSON and starts with `{` or `[` is read as YAML, as in a template: `{bins: 4}`. Empty is the only missing marker, so `NA` in a note column is text.
- `read_table` reads columns with their dtypes, and drops `status`, `record`, `failure` and `newer`, which `frames.with_results` adds.
- `frames.with_results` also adds a column per plain output of the spec (`table.plain_outputs`), such as `pid` of an export to SciCat, and `read_table(path, spec.params, plain_outputs(spec))` drops them. So a batch table may have no note with the name of a plain output: `batch.set_table` rejects it.
- A plain output is text, a number, true or false, or a `ScalarVariable`. A cell of a `ScalarVariable` holds its unit, as `5000.0 mm`, a float has all its digits, and a time is in UTC, as `2026-11-30 10:02:11 UTC`.
- A note column of a `.csv` or `.tsv` file is text, so `0342` stays `'0342'`. A note column of a `.xlsx` file keeps the type of its cells if that is text, a number, a whole number or true/false; else it is text.
- A cell that a source adds or replaces takes the dtype of its column of the batch table, if that column holds a value: a run number of a source is text in a note column that a `.csv` file made text.
- A header that is not exactly a parameter name, such as `Run`, is read as a note column, and `run` has no column: every row uses its setting, or the settings are rejected if there is none.

## Chains

A cell can refer to an output of another record: `'r17.centre'` at a parameter that accepts an output (typed `Referenced[...]` in the spec).
Here `find` is a batch of the spec that finds the beam centre, and `iofq` a batch with the column `beam_centre`:

```python
centres = find.reduce(left_to_reduce(find.state()))   # {key: Record}
table = iofq.table()
for key, record in centres.items():
    table.loc[key, 'beam_centre'] = str(record.ref('centre'))
iofq.set_table(table)
```

Without such code, a row source that reads `find` with a field `Referenced[BeamCentre]` makes the rows of `iofq` from the results of `find` ([Reading a batch](#reading-a-batch)).
Both batches can follow, and a step steps `find` before `iofq` ([Follow](#follow)).
So a row of `find` whose reduction ended before the step of `iofq` comes into `iofq` in the same step, and one that still runs comes at a later step.
A row of `iofq` keeps the record of `find` that it was added with: a newer result of that row of `find` does not reach it until a person replaces the row ([Follow](#follow)).

A cell may refer to a record that still runs. If that record failed or was cancelled, the row has the problem "the record it reads is failed". If its outputs are cleared, the problem says how to point the cell to a new result ("Clearing outputs").

## Workspaces of a root folder

A workspace folder states in `workspace.json` the proposal and the file source it is opened with.
A root folder holds workspaces:

```
ROOT/
  336349/
    workspace.json   {"proposal": "336349", "files": "scicat:staging.ess",
                      "title": "LoKI commissioning", "description": "..."}
    log.jsonl  store/  definitions/
  local-test/
    workspace.json   {"proposal": "local", "files": "local", ...}
    files.csv  log.jsonl  store/  definitions/
```

| `files` | The file source |
|---|---|
| `local` | `files.csv` of the folder, as `essbatch files` writes it; while the folder has no `files.csv`, it lists no file |
| `scicat:PROFILE` | the raw datasets of the proposal in the SciCat of the scitacean profile `PROFILE` |

Every workspace folder has a `workspace.json`: `open_workspace` and `essbatch` refuse a folder without one.
`create_workspace` writes it, and `essbatch files` writes it if it is missing.
The proposal and the file source belong to the workspace, not to a batch.
Cells such as `run:385`, and keys such as `385`, refer to files by names that only this file source resolves.
So another proposal is another workspace.
Several workspaces may share a proposal: the name of the folder identifies a workspace.

```python
header = WorkspaceHeader(Header('LoKI commissioning'), proposal='336349',
                         files='scicat:staging.ess')
folder = create_workspace(root, '336349', header)   # ROOT/336349/workspace.json
workspaces(root)                                    # ['336349', ...], sorted
header = read_workspace_header(folder)
allowed = file_sources(['local', 'scicat:staging.ess'])
client, definitions = open_workspace(folder, header, BINDINGS, allowed=allowed)
remove_workspace(root, '336349')                    # deletes the folder
```

An application states the file sources it allows, and `open_workspace` raises `ValueError` for a workspace of another one.
A file source of SciCat logs in at its first query, with `ess.apps.scicat.login`: once per profile and process, shared with the catalogue of `essbatch -c`.
`essbatch` allows the file source of the folder it opens.
A test passes its own `FileSources`, such as a fake of SciCat, and needs no network.
The name of a workspace follows the rule of a label of a batch (`definition.check_label`).
The launch page of [`web/README.md`](../src/ess/batch/web/README.md) lists the workspaces of a root folder, makes, closes and removes them, and opens each at its own URL.

## An application

An application of the batch layer, such as LoKI's I(Q), is one `ess.batch.App`: the bindings, the row sources, the batches a new workspace gets, and what the page shows.
The page and `essbatch` read it:

```python
LOKI = App(
    title='LoKI I(Q)',
    bindings=BINDINGS,
    sources=SOURCES,  # row sources by name
    staged=STAGED,
    first={
        'local': [
            FirstBatch(source='runs', spec=RUN_SUMMARY, title='Runs', follow=True),
            FirstBatch(source='measured-runs', spec=IOFQ, title='I(Q)',
                       reads={'runs': 'Runs'}),
            FirstBatch(source='subtracted', spec=SUBTRACT, title='Subtracted',
                       reads={'runs': 'Runs', 'iofq': 'I(Q)'}),
        ],
        'scicat': [
            FirstBatch(source='runs', spec=RUN_SUMMARY, title='Runs', follow=True),
        ],
    },
    views={
        IOFQ.name: [
            View(title='I(Q)', function=iofq, returns=Curve),
            View(title='I(Q) by band', function=iofq_by_band, returns=Curves),
            View(title='Transmission', function=transmission, returns=Curve),
        ],
        ...
    },
    writers=WRITERS,
    description_templates={SUBTRACT.name: 'Sample {key}, can subtracted {can}'},
    summaries={IOFQ.name: run_range},
)
```

```sh
python -m ess.batch.web ess.instruments.loki.app:LOKI ROOT --scicat staging.ess
essbatch -w ROOT/NAME -a ess.instruments.loki.app:LOKI batches
```

`first` holds the batches that a workspace opened with no batch gets, by the kind of its file source.
`writers` holds the file formats of the results of a spec besides scipp HDF5, the default first: the formats of its export specs and of the downloads of the page.
`description_templates` holds the description template of the results of a spec: the `about` of each row of its export batches ([Exports](#exports)).
It is filled per row from `{title}`, the title of the batch read, `{name}`, the name of the row, `{key}`, and each column of the batch read.
A row of "Subtracted" with key `70004` and can `70001` is described as `Sample 70004, can subtracted 70001`, then the `description` of the export batch.
A cell that refers to an output or a file fills as that reference: `{sample}` of this row is `r4.iofq`, not the name of the sample.
`summaries` holds a function per spec that returns a one-line summary of a batch from its batch table, such as `runs 60301–60327`; the header of the page shows it (see the docstring of `App.summaries`).
A local workspace gets "Runs" first, and it follows, so that each run listed gets a row.
The `reads` of a first batch gives, for each batch that its source reads, the title of a first batch made before it in the same list: "Subtracted" reads "Runs" as `runs` and "I(Q)" as `iofq`.
A demo or a test changes a field with `dataclasses.replace`, such as whether a first batch follows.
What depends on the workspace or the deployment is not in the `App`: the settings that a new batch starts with, which refer to records, and where the exports go (`App.bind(exports=..., catalogue=...)`, `essbatch -c`).
`essbatch` runs the rows of the specs in `staged` through a stage, as the page does.

`views` holds what the tab Result offers for the results of a spec, by spec name; the first view is the default.
A view (`ess.apps.plotting.View`) is a function of one result.
It receives the outputs as attributes named as the fields of the spec's `outputs`, and returns scipp data with its kind, not a figure:

```python
def iofq(outputs: IofQOutputs) -> Curve:
    return Curve(outputs.iofq.intensity, quantity='I(Q)', xscale='log', yscale='log')
```

A kind is an item, a curve, an image or a value, and how many of them a row has:

| | one per row | several of one row |
|---|---|---|
| curve | `Curve` | `Curves` |
| image | `Image` | `Images` |
| value | | `Values` |

A `Curve` is one 1-D array per row: the page draws the rows chosen in one figure, a colour per row.
`xscale` and `yscale` are the scales of its axes, `'linear'` (the default) or `'log'`.
Every other kind shows one row: the active row if rows are selected, else the newest row.
The active row is the row selected or clicked last among the rows selected.
`Curves` are several labelled 1-D arrays of one row, such as I(Q) by wavelength band, with scales as of `Curve`: the page draws them in one figure, a colour per label.
An `Image` is a 2-D array of one row with markers on it, such as a detector image with the beam centre: the page draws a heatmap, on the colour scale `scale`, and the legend names the markers.
`Images` are several labelled `Image` of one row, such as the detector image of each bank: the page draws a figure per image, titled by its label, three in a row where the tab is wide enough.
Each image keeps its quantity, markers and colour scale, and a marker label has one colour in all images.
The toggles **log x** and **log y** show the scales of the curves drawn, and a person may change them for one view of one batch; images have linear axes.

`Values` are labelled values of one row, each text, a number, true or false, a `ScalarVariable` (`ess.spec.scipp_types`), or `None`.
The page shows a line per label, with the unit of a `Variable` in the label.
For the output `info` of LoKI's run summary (`RunSummaryOutputs`):

```python
def run_info(outputs: RunSummaryOutputs) -> Values:
    info = outputs.info
    return Values({'Start time': info.start_time, 'Detector carriage': info.carriage_position})
```

```text
Start time               2026-11-30 10:02:11 UTC
Detector carriage [mm]   5000
```

A time of scipp has no time zone. The page shows it in UTC, the zone of the times in ESS files.
`fields('info')` returns a view function that returns the fields of the output `info`, a group, each labelled by its title: LoKI's view "Run info" is `View(title='Run info', function=fields('info'), returns=Values)`.
A spec without views has the view "Outputs": the plain outputs (`table.plain_outputs`) of one row, a list as a line per item.
Rows are compared in the batch table, where each plain output is a column.

`returns` states the kind, so that the page knows whether the rows overlay before it reads an output.
An output is read when the function first uses it, so a view reads only the outputs it draws.
A param of the request named in `inputs` is passed to the function as a keyword argument: a reference to a whole output as the value of that output, any other value as it is.
The app of `ess.apps.panel` offers the same views, `App(client, views=LOKI.views)`, for the record of the output selected, and draws them with plopp (`ess.apps.panel.figures`).
The network in the header of the page draws each batch in the column of its workflow ([`web/README.md`](../src/ess/batch/web/README.md), "The browser").
Except in a cycle, a workflow is right of the workflows whose outputs may fill its parameters, and right of the workflows of the batches that the sources of its batches read. So the workflow of the batch of the runs is left of the workflows whose batches read it.
The form "New batch" and the panel of the network state each reference that a workflow requires and that no batch can give yet, such as the masks of I(Q) before a batch of Pixel masks has a row done.
The page shows a parameter or an output by its title, else by its name in words: an output `iofq` without a title shows as `Iofq`.

## Exports

An export batch takes the results of a batch read out of the workspace, a row per result, by an export method.
The afternoon of the [example](#one-example-followed-through) is exported to the catalogue:

```python
from ess.batch.export import create_export
from ess.apps.scicat import principal_investigator

pi = principal_investigator(catalogue, '12345')    # Person(name=..., email=...)
export = create_export(intake, 'afternoon', 'catalogue', contact=pi)
export.table()
#        result    name
# key
# 60339  r17.iofq  water
# 60340  r18.iofq  sample A
export.settings
# {'dataset_name': 'Afternoon {name}', 'description': '', 'owner': 'Ada Lovelace',
#  'contact_email': 'ada@example.org'}
export.reduce(['60339', '60340'])                  # one dataset per row
```

The batch layer makes an export spec per export method of each spec bound with an output of a group type that no other output of it has, such as `loki-iofq` with `iofq`: `export-files-loki-iofq` and `export-catalogue-loki-iofq`.
`App` raises `ValueError` for a binding whose spec name starts with `export-files-` or `export-catalogue-`.
Its row source `export-loki-iofq` reads the batch exported as `results`, and makes a row per row with status `done` or `settings changed`, keyed alike.
It fills `result`, a reference to the result; `name`, the note `name` of the row read, or empty; and `about`, the description template of the spec filled per row, or empty.
The parameter `name` names the row on the page (`table.row_names`), so the grid shows it as Name and not as a column; an empty `name` names a row by its key.
A column that the template refers to is required of the batch read: `intake.create` raises `ValueError` naming it if the batch lacks it.
The other parameters are settings, or columns where a person makes them so (ADR 0012):

| Parameter | Default |
|---|---|
| `dataset_name` | `'{name}'`, with the placeholders `{name}` and `{key}` |
| `description` | `''`, after `about` |
| `format` | the first writer of the spec, else scipp HDF5 |
| `outputs` | every output |
| `keywords` | none |
| `owner`, `contact_email` | required by the catalogue export spec |

`create_export` gives the batch its first settings: the title of the batch read before `{name}`, its description, and the owner and contact given; `settings` replaces any of them.
It titles the batch after the batch read, "Afternoon: SciCat export" or "Afternoon: Files export", then "Afternoon: Files export 2".
It refuses a second export batch of the afternoon to the catalogue, and names the first.
`intake.create(export_spec_name('loki-iofq', 'files'), source='export-loki-iofq', upstream={'results': 'afternoon'}, ...)` makes the same batch with other settings.
An export batch may follow, and exports each result once its row is `done`.

A row with status `done` is exported, and the outputs of its record state where: `pid` for the catalogue, `folder` and `files` for files.
How the page shows them is in the [README of the page](../src/ess/batch/web/README.md#the-browser).
A failed upload is a failed row.
If the catalogue rejects the dataset, the files are removed, and reducing the row again uploads again.
If it fails otherwise after the transfer, the files stay, and reducing the row again fails and names the record to look for in the catalogue.
A files export writes a row into `<exports root>/<label>/<key>/`, and replaces that folder whole, so it can be repeated.
The exports root is `exports` in the workspace folder, and removing an export batch to files deletes its folder: `manager.remove` returns the folder it deleted, which the page and `essbatch remove` name.
While a record of the batch is pending, `manager.remove` raises `ValueError`, since that record would write the folder again.
`essbatch files` skips `exports` when it scans the workspace folder for data files.

A result is exported to the catalogue once, since a dataset is not replaced.
A row is final if its record completed and refers to the result that the row refers to now: `RowState.final` is true, whatever the status.
A final row has status `done`, whatever changed since, and is not reduced again: `batch.reduce` raises "it ran already", and the rules, the counts and the menus of the page leave it out.
So a row whose dataset name a person edited after the export stays as it is.
The binding refuses a result that a completed record of a catalogue export spec exported already, and names the PID, such as in a second export batch of the afternoon that `intake.create` made.
In one process the uploads run one at a time, and the binding also refuses a result that it uploaded.
A row of the afternoon that is reduced again gives a newer result; replacing the row of the export batch from its source makes it `outdated` and not final, and it is exported as a new dataset.
Cancel does not stop an upload that has started: the dataset exists, the row is `cancelled`, and the log of the server names the PID in a warning.

Every place where the workspace is opened binds the export specs. The exports root and the catalogue are given once, to `App.bind`:

```python
bound = app.bind(exports=exports_root(folder), catalogue=catalogue)   # Bound
client, definitions = open_workspace(folder, header, bound.bindings, allowed=...)
pages = pages_of(app, client, definitions, header, bound)   # the manager deletes in bound.exports
```

The catalogue export specs are bound also without a catalogue, and each of their records fails and says so.
The `Intake` registers `App.row_sources`, the row sources and the export sources.
The form "New batch", the unmet needs on the page, and `essbatch specs`, `sources` and `map` leave out the export specs and sources (`ess.batch.export.is_export_spec`).
On the command line, `essbatch export-batch -l afternoon --to catalogue` makes the export batch `afternoon-catalogue` with the first settings of `create_export`, and exports each row; `--set NAME=VALUE` changes a setting, `--as LABEL` names the batch, and `--to catalogue` needs `-c`.
Run again, it refuses, since the export batch exists; `essbatch reduce -l afternoon-catalogue` exports the rows left, such as a failed upload.
`essbatch export -l afternoon DIR` writes the results to `DIR` in a format of the spec, and makes no export batch.

## What is stored on disk

| File | Content | Writer |
|---|---|---|
| `definitions/labels/<label>/header.json` | `{"title": ..., "description": ...}` | manager |
| `definitions/labels/<label>/settings.json` | a template: the spec, the settings, the source columns as `blanks` | `Batch` |
| `definitions/labels/<label>/table.json` | `{"schema": ..., "data": [{"key": "60339", "run": "run:60339", ...}]}` | `Batch.set_table` |
| `definitions/labels/<label>/source.json` | `{"row_source": "measured-runs", "seen_keys": ["60337", ...], "follows": true, "upstream": {"runs": "runs"}}` | `Intake` |
| `definitions/format.json` | `{"format": 2}`: the format of the files above | `FolderDefinitions`, before its first write |
| `store/`, the log | the records | the workspace |
| `exports/<label>/<key>/` | the files of a row of an export batch to files | its binding |
| `workspace.json` | `{"proposal": ..., "files": ..., "title": ..., "description": ...}` | `create_workspace`, `essbatch files` if it is missing |

`source.json` exists only for a batch made from a row source.
Each file of `definitions/` has one writer, and `FolderDefinitions` writes it whole through a temporary file.
`write_workspace_header` writes `workspace.json` whole through a temporary file; nothing changes it once it is written.
`settings.json` has the shape of a template file of the client, and `table.json` that of pandas' `to_json(orient='table')`.

A label is a batch if and only if `header.json` exists.
`manager.create` writes the batch table and the settings, then the header.
`manager.remove` deletes the header, then every other file of the label, `source.json` too.
So whether a batch follows goes with its label: a batch made again with the label does not follow unless made so.
`intake.create` makes the batch with the manager, then writes its `source.json`. If the definitions reject that write, it removes the batch again.
A process that stops between the header and the `source.json` of `intake.create` leaves a batch made without a source, which has no available rows and does not follow.

`FolderDefinitions` rejects a folder with labels and no `format.json`, or of another format, with a `ValueError` that ends "make a new folder".
A folder read with the wrong meaning would reduce rows with wrong values, and no folder is migrated.

## Testing an application

- Test a row function on frames, without a workspace ([A row function without a workspace](#a-row-function-without-a-workspace)).
- Test the batch on `ess.apps.local()` or a folder workspace with fake workflows (`ess.apps.testing`). They start in milliseconds, and reject and fail as real ones do.
- Use `FolderDefinitions(tmp_path)`, and make the manager and the `Intake` again to test a restart.
- `packages/essbatch/tests/toys.py` and `conftest.py` show the pattern. In `toys.py`, `RUNS` is the source of a batch of the runs, and `PAIRED` and `SHIFTED` read that batch.

## What it does not do

- A step never changes a cell or removes a row.
- Nothing follows the file source: a change of `files.csv` or of the catalogue changes no row that a batch has, the batch of the runs too.
- A role written into a batch table changes no picker: a picker offers files by the metadata of the file source.
- No range of runs is stored: "from run 60339 on" is the choice of rows when the batch is made.
- The batch layer has no lock: whoever serves holds one.
