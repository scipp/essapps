# ADR 0015: A row of an accumulating batch is an accumulator until a person closes it

- Status: proposed
- Deciders: Simon
- Date: 2026-12-09

## Context

The terms are those of [batch.md, "Terms"](../../../packages/essbatch/docs/batch.md#terms) and of [accumulators.md](../accumulators.md).
A *table cell* is a cell of a parameter column that is a table of the spec ([params.md](../../../packages/essspec/docs/params.md#tables-several-runs)).
Its value is a list, whose items this ADR calls *elements*; accumulators.md calls them rows.

A sum over runs grows while the runs are measured: the runs of one sample, or the angles of a rotation scan ([user stories](../user-stories.md) B2 and D7).
In a batch, the row source gives each grown list a new key, and each new row is a plain request over all its runs ([ADR 0013](0013-follow-adds-the-rows-not-considered.md)).
A list that grows to N runs then costs N(N+1)/2 additions of a run, and N records that each hold their outputs.
For the 300 runs of D7 that is 45150 additions and 300 volumes, where one volume has up to hundreds of GB ([ADR 0003](0003-accumulators-add-in-place.md)).

An accumulator adds each run once and holds one driver ([ADR 0006](0006-the-unit-is-an-accumulating-workflow.md)).
No batch opens one, so a person can accumulate in a notebook and not on the page.
Three rules of an accumulator do not fit a row as [ADR 0012](0012-a-batch-is-a-table.md) defines it:

1. An accumulator has no record until it is frozen, and a freeze ends accumulation. The result of a row is a record.
2. A push that fails stops the accumulator for good.
3. The workspace holds an accumulator in memory, and no call opens it again after a restart.

## Decision

**A batch is made to accumulate, or not, as it is made to follow. Each row of an accumulating batch is one accumulator: its table cells hold the elements pushed, and its other values are fixed. A step of Follow appends the new elements that the source lists to a table cell, and pushes them. The row has status `accumulating`, and its outputs are read by copy, until a person closes it. Closing freezes the accumulator, and the record of the freeze is the result of the row.**

- **A batch may accumulate if the binding of its spec makes accumulators** and a table of the spec is a parameter column. A batch that does not accumulate works as before.
- **The row source gives a list that grows the same key.** A step appends only where the list of the source starts with the list of the cell. A person may append to a table cell too, and the next reduction pushes what they appended. Any other difference from the source is a changed row, which no step touches ([batch.md, "Follow"](../../../packages/essbatch/docs/batch.md#follow)).
- **A row that accumulates has no record.** The page draws it from copies of the outputs of the logged state. It is not published, and no row source reads it.
- **A person closes the rows they choose.** A closed row has status `done`. A run that the source lists after the close makes it a changed row.
- **A step appends only to a row with status `accumulating`.** A changed setting gives the row status `settings changed`, and an edit other than appending gives it status `outdated`. A person then closes it with the values it has, or reduces it again.
- **Reducing a row again opens a new accumulator and pushes every element of its cells.** This is the only way back from a stopped accumulator.
- **A failed push gives the row status `failed`, and the failure states which element failed.** A person removes the element from the cell and reduces the row again.
- **After a restart, a row that was not closed has status `ready`,** since it has no record and no accumulator. A step reduces it as any ready row without a result. Only the batch table is stored.

## Alternatives considered

- **A new key per grown list in every batch**, as now. The cost grows as N², which rules out D7.
- **The batch is one accumulator, with a row per run.** A spec with two tables, such as sample and can, has no single batch table. Which runs form a sum would be decided outside the row source.
- **A freeze after each push**, so that each state has a record. A freeze ends accumulation, so each state would push every element again.
- **The row source closes a row**, such as when the next sample starts. A person knows when a series has ended. A rule can call the same close later.
- **Skip an element whose push failed.** State n would differ from the plain request over the first n pushes (ADR 0003).
- **Store the state of the driver to survive a restart.** The binding has no call for it, and each stored state is a copy of the volume.
- **Store next to the batch which rows accumulate or failed**, as `seen_keys` are stored. After a restart the accumulators are gone, so only the status `failed` would survive, as a second state to hold in step with memory.

## Consequences

- `client.freeze` needs `label` and `member`, as `submit` has them. Without them the record of a freeze is not found as the result of a row.
- ADR 0013 states that a step sets no cell. On acceptance it gets one exception: appending to a table cell of a row with status `accumulating`.
- A restart reduces every row that was not closed again, from all its elements. So a person closes the rows that are finished.
- A failed row is tried again after a restart, where a step never retries a failed row of another batch.
- Removing a bad run from a sum (B2) adds every remaining run again.
- A sum is safe from a run that fails if its table accepts the outputs of a batch with a row per run. The row source of the sum receives only the rows done, so a bad run fails in that batch and is never pushed.
- The workspace holds one driver per row that accumulates, until the row is closed or reduced again.
- The status of such a row is read from the one `Batch` of its label, not from the records. A second `Batch` made in code on the same label does not show it.
- A command of `essbatch` that ends, such as `reduce`, closes the rows it accumulated. Only the page and `essbatch follow` hold a row open.
- A spec bound to a driver has no stage (ADR 0006), so an accumulating batch does not compute once what depends only on the settings.
