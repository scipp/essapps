# ADR 0015: A batch may combine the rows of a group into one result, through an accumulator

- Status: proposed
- Deciders: Simon
- Date: 2026-12-09

## Context

The terms are those of [batch.md, "Terms"](../../../packages/essbatch/docs/batch.md#terms) and of [accumulators.md](../accumulators.md).

A sum over runs grows while the runs are measured: the runs of one sample, or the angles of a rotation scan ([user stories](../user-stories.md) B2 and D7).
In a batch, a sum is one row whose cell holds the list of its runs.
The row source gives each grown list a new key, and each new row is a plain request over all its runs ([ADR 0013](0013-follow-adds-the-rows-not-considered.md)).
A list that grows to N runs then costs N(N+1)/2 additions of a run, and N records that each hold their outputs.
For the 300 runs of D7 that is 45150 additions and 300 volumes, where one volume has up to hundreds of GB ([ADR 0003](0003-accumulators-add-in-place.md)).

An accumulator adds each run once and holds one driver ([ADR 0006](0006-the-unit-is-an-accumulating-workflow.md)).
Its table of rows has the shape of a batch table, and a push that of a step of Follow.
No batch opens one, so a person can accumulate in a notebook and not on the page.
Three rules of an accumulator do not fit a batch as [ADR 0012](0012-a-batch-is-a-table.md) defines it:

1. An accumulator has no record until it is frozen, and a freeze ends accumulation. The result of a row is a record.
2. A push that fails stops the accumulator for good.
3. The workspace holds an accumulator in memory, and no call opens it again after a restart.

## Decision

**A batch is made to map its spec over the rows, as now, or to combine them. In a batch that combines, a row of the batch table is a row of one table of the spec, and a column chosen at making states the group of each row. Each group has one accumulator. A step of Follow adds rows as in any batch, and pushes the ready rows into the accumulator of their group. A person closes a group: its accumulator is frozen, and the record of the freeze is the result of each row of the group.**

- **A batch may combine if the binding of its spec makes accumulators.** The table whose rows the batch table holds is chosen at making. A cell of its column holds one row of that table, not a list.
- **Without a group column, the whole batch table is one group**, as for the scan of D7.
- **Every other value is fixed for a group**: a setting, or a cell in which the rows of the group agree. Rows of one group that differ there are incomplete.
- **A row has status `open` while the accumulator of its group holds it.** The page draws a group from copies of the outputs of the logged state. An open group has no record, so it is not published, and no row source reads it.
- **Closing a group gives its rows status `done`.** The record has the label of the batch, and the group as member.
- **A row added to a closed group is `ready`.** Reducing it opens a new accumulator and pushes every row of the group. So does reducing a group again after a row was removed or a setting changed.
- **A failed push gives the rows of the group status `failed`, and the failure states which row failed.** A step pushes nothing more into the group. A person removes the row, or corrects it, and reduces the group again.
- **After a restart, the rows of a group that was not closed are `ready`,** since they have no record and no accumulator. A step pushes them as any ready rows. Only the batch table is stored.

## Alternatives considered

- **A new key per grown list in every batch**, as now. The cost grows as N², which rules out D7.
- **A row per sum, whose list cell a step appends to.** A step would set a cell, against ADR 0013. A run would have no row, so no notes, no status, and no removal of its own.
- **One accumulator per batch, without groups.** The runs of twenty samples would need twenty batches.
- **A freeze after each push**, so that each state has a record. A freeze ends accumulation, so each state would push every row again.
- **The row source closes a group**, such as when the next sample starts. A person knows when a series has ended. A rule can call the same close later.
- **Skip a row whose push failed.** State n would differ from the plain request over the first n pushes (ADR 0003).
- **Store the state of the driver to survive a restart.** The binding has no call for it, and each stored state is a copy of the volume.
- **Store next to the batch which groups are open or failed**, as `seen_keys` are stored. After a restart the accumulators are gone, so only the status `failed` would survive, as a second state to hold in step with memory.

## Consequences

- `client.freeze` needs `label` and `member`, as `submit` has them. Without them the record of a freeze is not found as the result of a group.
- A step still adds rows and sets no cell, so ADR 0013 stands as it is.
- Removing a bad run from a sum (B2) is the removal of a row. Reducing the group again adds every remaining run again.
- Only one table of the spec grows with the rows. Another table, such as the can runs, is a setting, or a cell that the rows of a group share.
- A value that belongs to the sum, such as its transmission, is repeated in each row of the group, or is a setting.
- A restart pushes the rows of every group that was not closed again. So a person closes the groups that are finished.
- The rows of a failed group are pushed again after a restart, where a step never retries a failed row of another batch.
- A sum is safe from a run that fails if its table accepts the outputs of a batch with a row per run. The row source of the sum receives only the rows done, so a bad run fails in that batch and is never pushed.
- The workspace holds one driver per open group.
- Whether a group is open is read from the one `Batch` of its label, not from the records. A second `Batch` made in code on the same label does not show it.
- A command of `essbatch` that ends, such as `reduce`, closes the groups it opened. Only the page and `essbatch follow` hold a group open.
- A spec bound to a driver has no stage (ADR 0006), so a batch that combines does not compute once what depends only on the settings.
