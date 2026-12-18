## Project Overview

ESSapps is the application framework for the European Spallation Source (ESS).

## Pull requests and issues

If you are not working on behalf of a member of the scipp organization on GitHub, read `CONTRIBUTING.md`.

## Tests

[pixi](https://pixi.sh) locks the dependencies in `pixi.lock`. `pixi run` installs the environment on first use, in any checkout or worktree.

```sh
pixi run test essbatch                                # one package, on all cores
pixi run test essbatch -- -k follow                   # pytest arguments go after --
pixi run pytest packages/essbatch/tests/web_test.py   # one file
pixi run -e lint lint                                 # pre-commit on all files
```

- The packages depend on each other in a chain: essspec ← essapps ← essbatch ← essinstruments. After a change to a package, run its tests and those of the packages to its right. CI does the same.
- The browser tests in `packages/essbatch/tests/browser` skip unless the page's libraries and a Chromium are there. Run `sh packages/essbatch/src/ess/batch/web/static/vendor.sh` once per checkout. Run `pixi run playwright install chromium` once per machine, unless `chromium` is on the `PATH`.
- A browser test that fails in a run of all tests and passes when run alone most likely has a race in the test. Run it alone, on your branch, before you revert a change or run the tests on `main`. Then make it wait for what it reads, as the docstring of `packages/essbatch/tests/browser/conftest.py` says, or report it in an issue. Do not leave it for the next run.
- The tests of essinstruments marked `real_data` download the tutorial data of esssans, take minutes and hold about 10 GB of memory per worker. CI runs them only when essinstruments itself changes, and every night. Locally: `pixi run test essinstruments -- -n 1`, or `-m "not real_data"` to leave them out.
- After a change to the dependencies in a `pyproject.toml`, run `pixi lock` and commit `pixi.lock`. `pixi update` moves the locked versions to the newest that `pixi.toml` allows. The nightly workflow also runs all tests without the lock, on the newest versions.

## Writing

Before you write or rewrite a docs page, a docstring, a comment, an error message, help text or an ADR, read `docs/developer/writing.md`. It says when not to write, where each text belongs, how to word it, and how to rewrite existing text in passes.

## Code Style

- Formatting: `ruff` (88 char lines)
- Type hints: required; `mypy` used but not strictly enforced
- Docstrings: NumPy format, no type annotations in params (sphinx-autodoc-typehints handles it)

```python
def process(x: int) -> float:
    """Short description.

    Parameters
    ----------
    x:
        Description of x.

    Returns
    -------
    :
        Description of return value.
    """
```

Single-sentence: `"""Returns the number of dimensions."""`
