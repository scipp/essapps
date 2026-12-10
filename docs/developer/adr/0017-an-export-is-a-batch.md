# ADR 0017: An export is a batch

- Status: proposed
- Deciders: Simon
- Date: 2026-12-10

## Context

The terms are those of [batch.md, "Terms"](../../../packages/essbatch/docs/batch.md#terms).

Before this decision, a batch had the *export options* beside its settings: a format, the outputs, a dataset name, a description, an owner and a contact, stored in a file of their own.
The page edited them in a tab "Export", wrote the results of the rows as files to a folder or uploaded each as a dataset to the catalogue, and stored the PIDs in another file.

Five problems followed:

1. **Settings existed twice.** The settings of a batch have a generated form, a draft on the server, per-row values as columns and the status `settings changed`. The export options had a hand-written form, a draft in the browser, no per-row value and no status.
2. **What was exported was not a table.** A published row showed a PID in one column. A failed upload raised, and the rows after it were not uploaded.
3. **A person could not give one row its own dataset name or description.**
4. **Nothing exported results as they arrived**: no export followed.
5. **An upload held the lock of the page** until the last upload ended.

## Decision

**An export is a batch of an export spec, which the workspace runs as any batch. For each spec whose results can be exported, the batch layer makes an export spec per export method, files in a folder of the server or a dataset in the catalogue, and an export row source that makes a row per result of a batch read. A row with status `done` is exported, and the outputs of its record state where. A result is exported to the catalogue once.**

- **A binding may receive its record and a client instead of params**, and reads the result through the client. The workspace rejects such a binding if it also serves stages or accumulators. It must not submit, wait or compute through the client, which would deadlock with one worker.
- **A result is exported to the catalogue once.** A row whose catalogue export is `done`, `settings changed` or `cleared` is not exported again, and clearing skips these records, so the PID stays. The binding refuses a result that a completed record of its spec has exported already, and names the PID: this covers a second export batch and an edited dataset name. A row that refers to a newer result is `outdated` and is exported as a new dataset.
- **A files export can be repeated.** It writes a row into `<exports root>/<label>/<key>` and replaces that folder whole. The exports root belongs to the deployment, by default `exports` in the workspace folder. Removing the export batch deletes its folder.
- **The parameters of an export spec are generated.** The export row source fills the result, the name of the row and, where the spec has a description template, that template filled per row. The dataset name, the description, the format, the outputs, the keywords, the owner and the contact are settings, or columns where a person makes them so. The catalogue export spec requires an owner and a contact.
- **The format and the outputs are text checked against the values offered**, and the form offers a picker and a box per value. The digest of an export spec does not change when an application adds a writer or an output.
- **A spec can be exported if it has an output of a group type that no other output of it has.** The workspace accepts as the result any record whose output fits that type.
- **A row source may read a column of a batch that the batch table lacks, as empty, and may state the statuses of the rows whose results it reads.** The export row source reads the results of rows with status `done` or `settings changed`. This amends a bullet of [ADR 0016](0016-the-runs-are-a-batch.md).
- **The export specs are bound wherever a workspace opens**, the catalogue export specs also without a catalogue. Their records then fail and say that the server has no catalogue.
- **Whatever lists the specs and the row sources for a person to choose leaves out the export specs and the export sources**: the form "New batch", the map of the workflows, and `essbatch specs`, `sources` and `map`.
- **The page makes an export batch from the batch shown**, shows the export batches of a batch after it in the header chain, and shows the plain outputs of a result, such as a PID, as columns.
- **Download stays one click on every batch**, without an export batch: a zip of the rows selected, in a format of the spec.
- **The export options go**, with the tab "Export", the stored PIDs, and the commands `essbatch export-options` and `publish`.
- **Exports share the queue of the workspace** with the other batches.

## Alternatives considered

- **Render the export options with the generic form of the settings.** There is no table of exports, no status and no Follow.
- **An export batch that the workspace does not run.** It is a second kind of batch.
- **The record as a text parameter instead of a reference.** Nothing checks it at submit, provenance does not link it, and clearing does not spare it.
- **One export spec for all specs.** Any result would fit, and the form could not offer the formats of the spec exported.
- **Download as an export method.** A download needs no record and should leave nothing on the server.
- **A client given to the export bindings after the workspace opened.** Pending records run before it, and a server shares bindings across workspaces.
- **`Literal` types for the format and the outputs.** The digest of every export spec would follow the writers of the application, and earlier exports would become records of an unbound spec.
- **The dataset name and the description as source columns.** A source column takes no setting, and replacing a changed row would undo a person's edit.
- **Export to the catalogue again when a row is reduced again.** The catalogue keeps the wrong dataset, and a new result has its own way to the catalogue.

## Consequences

- A failed upload is a failed row, and the rows after it are exported.
- An export batch can follow, and exports each result as it arrives.
- Cancel does not stop an upload that has started: the dataset exists and the record is cancelled. The binding logs the PID, as it does for a process that stops between the upload and the end of its record. Such a row can be exported again, as a second dataset.
- An upload no longer holds the lock of the page, but with one worker it delays the reductions behind it.
- A catalogue export whose dataset name a person edits fails, naming the dataset that exists.
- A result exported by an export batch that was removed is not exported again by a new one.
- A spec without an output of a group type of its own, such as a summary of a run that is one number, has no export batch. Its results are still downloaded.
