# A batch as a stream processor

For a developer who knows `ess.reduce.streaming.StreamProcessor` and wants to understand or change the batch layer.
After reading you can name the part of `ess.batch` that does the work of each part of a `StreamProcessor`, and what a batch has that a `StreamProcessor` lacks.

The terms of the batch layer are those of [batch.md, "Terms"](../../packages/essbatch/docs/batch.md#terms).
The example is LoKI's two batches: "I(Q)", of the row source `measured-runs`, and "Subtracted", whose row source `subtracted` reads "I(Q)".

## The same shape

A `StreamProcessor` receives chunks and pushes what it computes from each chunk into accumulators.
It computes its targets from what the accumulators hold.
A workspace does the same with files in place of chunks.
A cylinder holds everything received so far, as an accumulator does, and an arrow is a provider:

```mermaid
flowchart LR
    files[("files table")]
    iofq[("batch table of I(Q)")]
    done[("records of I(Q)")]
    subtracted[("batch table of Subtracted")]
    out[("records of Subtracted")]
    files -->|"measured-runs"| iofq
    iofq -->|"loki-iofq, per row"| done
    files -->|"subtracted"| subtracted
    done -->|"subtracted"| subtracted
    subtracted -->|"loki-subtract, per row"| out
```

| `StreamProcessor` | Batch layer |
|---|---|
| chunk | a file listed, or a row of the batch read with status `done` |
| accumulator | the files table, a batch table with its `seen_keys`, the records of a label |
| provider | a row source, or a spec |
| dynamic key | a parameter column: a blank of `Batch.template()` |
| context key | a setting: a value of `Batch.template()` |
| what is computed once from the context | the stage of a staged batch |
| `accumulate`, then `finalize` | `auto.add`, then `auto.reduce` |
| where reading starts | `Range`, the `choose` of `Intake.create` |
| target | an output of the spec |

A staged batch of a spec bound to a pipeline, and a `StreamProcessor`, both cut their pipeline with `sciline.Stage`.
Both cut it between what depends only on the context and what depends on a chunk.

## Two kinds of provider

| | Row source | Spec |
|---|---|---|
| reads | every row of its tables | one row |
| returns | any number of rows | one record |
| runs in | the controller, at each step | the workspace |
| on a new row | runs again on every row | runs on the rows without a result |

**A row source receives every file at each step, not the new ones.**
A pairing needs the earlier files, such as the can of a sample ([automatic-reduction.md](automatic-reduction.md#why-a-step-reads-every-file)).
So a batch table reads the whole of the accumulator before it.
`StreamProcessor` rejects an accumulator that depends on another one, so one `StreamProcessor` has no such chain.

**A spec is the operation on one row, as a provider that reads one event.**
`Batch.reduce` is the loop over the rows.
Since a spec reads one row, reducing each row once gives the same records as reducing every row after each new one.
A step of Follow therefore reduces only the rows without a result.

## What a batch has and a `StreamProcessor` lacks

- **A row has a key.** A person removes, replaces or edits one row, and each row has a status. An event in an accumulator cannot be addressed.
- **A rule for an input that changes after a row read it.** `StreamProcessor.set_context` applies to later chunks, and nothing marks what was accumulated before. A batch changes no row either ([ADR 0013](adr/0013-follow-adds-the-rows-not-considered.md)), and marks the row: `settings changed`, `outdated`, or a newer result of a record that it reads ([batch.md](../../packages/essbatch/docs/batch.md#the-state-of-a-row-and-the-rules-over-it)).
- **A person writes to the table.** The batch table is stored, and no step computes it again from the files ([ADR 0012](adr/0012-a-batch-is-a-table.md)). What a `StreamProcessor` accumulated can be computed again from its chunks.
- **A row may fail, or still run.** A row source receives only the rows of the batch read with status `done`.

## Three levels of accumulation

| Level | A chunk is | Held by | Guide |
|---|---|---|---|
| in a run | the events of a time interval | the accumulators of a `StreamProcessor` | essreduce |
| in a request | a row of a table of the spec, such as a run | the driver of an accumulator | [accumulators.md](accumulators.md) |
| in a workspace | a file, or a row with status `done` | a batch table | [batch.md](../../packages/essbatch/docs/batch.md) |

"Accumulator", "table", "row" and "push" in [accumulators.md](accumulators.md) belong to the middle level: its rows are combined into one record, and a row of a batch table is one record each.
A batch does not use the middle level.
A spec that reads several runs receives them as a list in one cell, and a list that grows is a new row, reduced from all its runs ([batch.md, "Follow"](../../packages/essbatch/docs/batch.md#follow)).
