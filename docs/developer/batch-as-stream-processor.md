# A batch as a stream processor

For a developer who knows `ess.reduce.streaming.StreamProcessor` and wants to understand or change the batch layer.
After reading you can name the part of `ess.batch` that does the work of each part of a `StreamProcessor`, and what a batch has that a `StreamProcessor` lacks.

The terms of the batch layer are those of [batch.md, "Terms"](../../packages/essbatch/docs/batch.md#terms).
The example is LoKI's three batches: "Runs", of the row source `runs`, "I(Q)", whose row source `measured-runs` reads "Runs", and "Subtracted", whose row source `subtracted` reads "Runs" and "I(Q)".

## The same shape

A `StreamProcessor` receives chunks of events and adds each chunk to its accumulators.
It computes its targets from what the accumulators hold.
In a workspace, the tables are the accumulators.
A file or a row is an event, and a chunk is what arrives between two steps of Follow.

```mermaid
flowchart LR
    files[("files table")]
    runs[("batch table of the runs")]
    summaries["records of the runs"]
    iofq[("batch table of I(Q)")]
    done["records of I(Q)"]
    subtracted[("batch table of Subtracted")]
    out["records of Subtracted"]
    files -->|"runs"| runs
    runs -->|"a summary, mapped over the rows"| summaries
    runs -->|"measured-runs"| iofq
    iofq -->|"loki-iofq, mapped over the rows"| done
    runs -->|"subtracted"| subtracted
    done -->|"subtracted"| subtracted
    subtracted -->|"loki-subtract, mapped over the rows"| out
```

A cylinder is a table, which holds everything received so far, as an accumulator does.
An arrow into a table is its row source: how rows are accumulated into it.
An arrow into a box is a provider: a spec mapped over the rows.
A box is what that provider returns.

| `StreamProcessor` | Batch layer |
|---|---|
| event | a file, or a row |
| chunk | the files, or the rows, that arrive between two steps |
| accumulator | a table: the files table, or a batch table with its `seen_keys` |
| how an accumulator adds a chunk | the row source of the table, then `auto.add` |
| provider | a spec mapped over the rows of a batch table |
| dynamic key | a parameter column: each row has its own value |
| context key | a setting: one value for every row, until it is changed |
| `accumulate`, then `finalize` | `auto.add`, then `auto.reduce` |
| where reading starts | `Range`, the `choose` of `Intake.create` |
| target | the records of a batch: the outputs of each row |

## A row source and a mapped spec

| | Row source | Spec mapped over the rows |
|---|---|---|
| reads | every row of the tables before its own | every row of its batch table |
| returns | every row that it makes now | a record per row |
| runs in | the controller, at each step | the workspace |
| on a new chunk | runs again on every row | reduces the rows without a result |

**A row source receives every row of each table that it reads at each step, not the new chunk.**
A pairing needs the earlier runs, such as the can of a sample ([automatic-reduction.md](automatic-reduction.md#why-a-step-reads-every-run)).
So a batch table accumulates from the whole of the tables before it.
`StreamProcessor` rejects an accumulator that depends on another one, so one `StreamProcessor` has no such chain.

**Only the source `runs` reads the files table, and no person edits that table.**
The batch of the runs is a batch table like the others: a person edits its cells, and the rows that the other sources make later read them.

**A spec is not a provider: it is the operation on one row, as an operation on one event.**
The provider is the spec mapped over the rows, and `Batch.reduce` is that loop.
The records of a batch are what this provider returns.
They are no accumulator, although the workspace stores them.

**A step reduces only the rows without a result, where `finalize` computes its targets again from everything accumulated.**
Since the spec reads one row, a new row changes no record of the rows before it.

## What a batch has and a `StreamProcessor` lacks

- **A row has a key.** A person removes, replaces or edits one row, and each row has a status. An event in an accumulator cannot be addressed.
- **A rule for an input that changes after a row read it.** `StreamProcessor.set_context` applies to later chunks, and nothing marks what was accumulated before. A batch changes no row either ([ADR 0013](adr/0013-follow-adds-the-rows-not-considered.md)), and marks the row: `settings changed`, `outdated`, or a newer result of a record that it reads ([batch.md](../../packages/essbatch/docs/batch.md#the-state-of-a-row-and-the-rules-over-it)).
- **A person writes to the table.** The batch table is stored, and no step computes it again from the tables that its source reads ([ADR 0012](adr/0012-a-batch-is-a-table.md)). What a `StreamProcessor` accumulated can be computed again from its chunks.
- **A row may fail, or still run.** A row source receives every row of a batch that it reads, and the cell of an output is empty until the row has status `done`.

## Three levels of accumulation

| Level | An event is | A chunk is | Accumulated by |
|---|---|---|---|
| in a run | a neutron | the neutrons of a time interval | the accumulators of a `StreamProcessor` |
| in a request | a row of a table of the spec, such as a run | the rows of one push | the driver of an accumulator |
| in a workspace | a file, or a row of a batch table | what arrives between two steps | a table |

[accumulators.md](accumulators.md) is the guide of the middle level, and [batch.md](../../packages/essbatch/docs/batch.md) that of the workspace.
"Accumulator", "table", "row" and "push" in accumulators.md belong to the middle level: its rows are combined into one record, and a row of a batch table is one record each.
A batch does not use the middle level.
A spec that reads several runs receives them as a list in one cell, and a list that grows is a new row, reduced from all its runs ([batch.md, "Follow"](../../packages/essbatch/docs/batch.md#follow)).
