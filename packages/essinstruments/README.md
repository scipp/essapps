# essinstruments

Specs and bindings of the reductions of ESS instruments, one subpackage per instrument (ADR 0007).
`ess.instruments.loki` holds LoKI's specs in `specs.py` and their bindings in `bindings.py`. The bindings need the extra `[loki]`.

[docs/loki-reduction.ipynb](docs/loki-reduction.ipynb) runs LoKI's specs on `local()`, on a raw file of LoKI with all nine banks and copies of it.
[docs/loki-batch.ipynb](docs/loki-batch.ipynb) reduces several samples from a table as a batch, in a notebook and from the command line.

## The LoKI application

`pip install 'essinstruments[loki-app]'` adds Panel, plopp, esssans, and the batch page. [docs/loki-app.ipynb](docs/loki-app.ipynb) starts the application in a notebook, on `local()` over a raw file of LoKI with all nine banks and copies of it.
The app offers the views of `ess.instruments.loki.views`, the same as the batch page.
To serve it in a browser, pass Panel a function that builds the app. Each session then builds its own app, which polls the client from a periodic callback of that session. An app built before `pn.serve` is never polled:

```python
import panel as pn

from ess.apps import FolderFiles, local
from ess.apps.panel import App
from ess.instruments.loki.bindings import BINDINGS
from ess.instruments.loki.views import VIEWS

pn.extension('tabulator')
files = FolderFiles('/data/loki-test', table)  # a row per file, as in the notebook
client = local(proposal='loki-test', files=files, bind=BINDINGS)
pn.serve(lambda: App(client, views=VIEWS).panel(), port=5006)
```

## The LoKI batch page

`python -m ess.batch.web ess.instruments.loki.app:LOKI ROOT` serves the batch pages of I(Q) (`ess.batch.web`) on the workspace folders in `ROOT`, with a launch page that lists them.
`python -m ess.instruments.loki.arrivals` serves it on a new folder into which made-up runs arrive over time: copies of a raw file of LoKI with all nine banks.
The [README of the page](../essbatch/src/ess/batch/web/README.md) shows how to start both. The docstring of `ess.instruments.loki.app` lists the steps before the first start.
