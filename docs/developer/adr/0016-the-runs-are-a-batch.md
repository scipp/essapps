# ADR 0016: The runs are a batch, and a row source reads tables

- Status: accepted
- Deciders: Simon
- Date: 2026-12-10

## Context

The terms are those of [batch.md, "Terms"](../../../packages/essbatch/docs/batch.md#terms).

Before this decision, a workspace had two kinds of table: the batch tables, and one table of the runs.

| | Table of the runs | Batch table |
|---|---|---|
| rows | every file listed now | added once and stored |
| a cell that no person set | followed the file source | never changes ([ADR 0013](0013-follow-adds-the-rows-not-considered.md)) |
| what a person set | a *correction*, stored by a wrapper of the file source | a cell |
| columns | the *marks*, a model of the application | parameters and notes |
| spec | none | one |
| shown in | a view of its own, the Runs view | the page of the batch |
| read by a row source | always, as its first argument | one batch, and of it only outputs |

Five problems followed:

1. **Storage, columns, editing and view existed twice**, once for the runs and once for a batch.
2. **Nothing could be computed for a run before it is reduced**, such as a summary of its file or a plot of a log. LoKI made a batch "Raw runs" with the rows of the Runs view, to apply a spec to each run.
3. **A row source could read no column of a batch**, such as a note that a person edited.
4. **A person could not remove a run**, or start the runs at a given run, as with any batch.
5. **Every batch that follows listed the files at each step.**

## Decision

**The runs of a workspace are a batch. A row source states the tables that it reads: the files table, which lists the files with the metadata of the file source, or batches. Of a batch it reads columns of the batch table and outputs of the records. What a person knows better about a run, they write into a cell of the batch of the runs.**

- **The batch layer does not know which batch holds the runs.** An application registers a row source that reads the files table and makes a row per run. It makes a batch of that source first, with a spec that reads one run, and lets it follow.
- **A row function receives one frame per table read**, under the name that the source gives the table.
- **Of a batch, a row function receives every row with its cells now.** The cell of an output is empty until the row has status `done`.
- **Each batch read is chosen when a batch is made from the source**, and stored with it.
- **An edited cell reaches the rows that a source makes later, and no row that a table has.** This is ADR 0013, which now holds for the runs too.
- **Nothing follows the file source.** A row is made from the metadata listed when it is added. Replacing a row from its source, which every batch offers, takes the metadata listed now.
- **A person edits a note cell on the page**, with the editor of its field in the notes of the row source.
- **A picker offers files by the metadata of the file source.** A role written into a batch table does not change what a picker offers.
- **A step of Follow steps a batch after every batch that it reads.**

This replaces "Corrections of runs belong to the workspace" of [ADR 0011](0011-a-person-makes-the-batches-of-a-workspace.md).
[ADR 0012](0012-a-batch-is-a-table.md) and ADR 0013 are unchanged.

## Alternatives considered

- **Keep the table of the runs and apply a spec to it**, by splitting a batch into a table and the spec applied ([#364](https://github.com/scipp/essapps/issues/364)). Two kinds of table remain, with two rules for a cell that no person set.
- **Keep the corrections in the file source, and show them on the page of one batch.** Two stores remain, and a table file of that batch lacks the columns a person edits.
- **An empty cell of the runs shows the metadata of the file source.** An empty cell already means the setting (ADR 0012), and the file source would read a batch table.
- **A picker reads the role from a batch table.** It needs a rule for which row describes a file, and for which batch wins if two disagree.
- **One batch read per source, with notes copied down a chain**, such as the can of a sample from the runs into the batch of I(Q). An edit of the can in the runs would not reach the next batch.
- **The application names the batch of the runs.** The batch layer would hold one batch that differs from the others.
- **A mark on each cell that a person wrote.** [ADR 0013](0013-follow-adds-the-rows-not-considered.md#alternatives-considered) rejected it for every batch table. The rows whose source makes them otherwise now are listed instead.
- **Read the corrections of a workspace made before this decision** into the cells of a batch. The code of the old mechanism would stay for a few workspaces of tests.

## Consequences

- A change of `files.csv` or of the catalogue changes no row that a batch has. A person replaces the rows from the source.
- No cell shows whether a person or the source wrote it.
- A run is known to the other row sources once the batch of the runs has its row. A person who removes the row keeps the run out of every row made later.
- Only a row source that reads the files table lists the files at a step.
- The spec of the runs shares the queue of the workspace with every other batch, so it has to be cheap.
- A batch that is read cannot be removed while a batch that follows reads it: the step of that batch raises.
- No page lists the batches that refer to a run.
- A workspace made before this decision keeps its batch tables and its results. Its corrections are not read, and its batches made from a row source add no rows until they are made again.
- The first cost that [#364](https://github.com/scipp/essapps/issues/364) lists is gone: the runs are a batch, with a spec.
