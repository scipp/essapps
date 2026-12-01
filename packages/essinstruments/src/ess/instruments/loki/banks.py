# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
One I(Q) over several detector banks of an esssans workflow.

Each bank runs a copy of the workflow with its own ``NeXusDetectorName`` up to
``BinnedQ[run, part]``, the numerator and denominator in Q and wavelength. A
provider inserted into each copy histograms the numerator in wavelength, unless
``ReturnEvents`` is true. The contributions of all banks are summed, and a final
stage, the workflow without a detector name, computes the outputs from the sums.
The sums are taken before the monitor term because that term is the same for all
banks: the final stage multiplies it in once, so its variance enters once and not
once per bank.

The values that the banks or the final stage read but that do not depend on the
bank, such as ``Position[NXsample, SampleRun]`` or ``MonitorTerm[SampleRun]``, are
computed once, by a run stage. ``sciline.prepare_stages`` cuts the run stage and
the final stage from one workflow, so the final stage receives these values as
inputs. Those that depend on no input of a call are computed when the function is
built, and are set as values in the workflow of each bank. The others, such as
the position when ``Filename[SampleRun]`` is an input, the run stage computes
once per call, and each bank receives them as inputs.

Each bank, the run stage and the final stage is a ``sciline.Stage``. Between
calls, a stage holds what does not depend on the inputs of a call: the values that
the rest reads, and the outputs. The run stage and the banks share the values set
when the function is built. A bank holds each contribution that no input
lies before: histograms in Q and wavelength, or events if ``ReturnEvents`` is
true. With an input before ``BinnedQ``, such as ``QBins``, a bank holds mostly
``QDetector[run, Denominator]`` instead, a dense array over its pixels and
wavelength. The run stage holds values such as the monitor terms.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, get_args

import sciline
import scipp as sc
from ess.sans.types import (
    BackgroundRun,
    BackgroundSubtractedIofQ,
    BinnedQ,
    Denominator,
    DimsToKeep,
    NeXusDetectorName,
    Numerator,
    ReturnEvents,
    RunType,
    SampleRun,
    WavelengthBins,
    WavelengthMask,
)
from ess.sans.workflow import merge_contributions

Key = Any

_MERGE_KEYS = tuple(
    BinnedQ[run, part]
    for run in (SampleRun, BackgroundRun)
    for part in (Numerator, Denominator)
)


class _NumeratorContribution(sciline.Scope[RunType, sc.DataArray], sc.DataArray):
    """
    ``BinnedQ[RunType, Numerator]`` of one bank, a histogram unless ``ReturnEvents``.
    """


def _numerator_contribution(
    binned: BinnedQ[RunType, Numerator],
    return_events: ReturnEvents,
    wavelength_bins: WavelengthBins,
    mask: WavelengthMask,
    dims_to_keep: DimsToKeep,
) -> _NumeratorContribution[RunType]:
    if dims_to_keep:
        raise ValueError(
            f'iofq_over_banks: DimsToKeep is {list(dims_to_keep)}, but the dims of '
            'different banks would be added together; set DimsToKeep to ().'
        )
    if mask is not None and not return_events:
        raise ValueError(
            'iofq_over_banks: a WavelengthMask needs ReturnEvents: esssans masks a '
            'histogram bin if one of its edges is in a masked range, but the '
            'denominator by the midpoint of the bin. Set ReturnEvents to True, or '
            'set WavelengthMask to None.'
        )
    if return_events:
        return _NumeratorContribution[RunType](binned)
    return _NumeratorContribution[RunType](binned.hist(wavelength=wavelength_bins))


def iofq_over_banks(
    workflow: sciline.Pipeline,
    banks: Sequence[str],
    *,
    inputs: tuple[Key, ...] = (),
    outputs: tuple[Key, ...] = (BackgroundSubtractedIofQ,),
    scheduler: sciline.scheduler.Scheduler | None = None,
) -> Callable[[Mapping[Key, Any]], dict[Key, Any]]:
    """
    Returns a function that computes ``outputs`` from the sums over ``banks``.

    A value that differs between banks, such as the direct beam, is given by a
    provider that reads ``NeXusDetectorName``::

        def direct_beam(bank: NeXusDetectorName) -> DirectBeam:
            return DirectBeam(curves[bank])

        workflow.insert(direct_beam)

    Building the function computes what the outputs need that does not depend
    on the bank and depends on no key of ``inputs``. For a run whose
    ``Filename`` is not in ``inputs``, this reads the file. So an error such as a
    missing file is raised when building, not by the returned function.

    The returned function may be called from several threads at once.

    Limits:

    - ``WavelengthMask`` needs ``ReturnEvents``. A histogram would be masked
      by the edges of its bins, and the denominator by their midpoints.
    - ``DimsToKeep`` must be empty, since the dims of different banks would be
      added together.
    - With ``UncertaintyBroadcastMode.upper_bound``, the variance of a direct
      beam is scaled per bank. For a curve that banks share, the sum over banks
      is not an upper bound.
    - The sum mixes the Q resolutions of the banks.
    - I(Qx, Qy) is not computed.

    Parameters
    ----------
    workflow:
        esssans workflow with all parameters set except ``NeXusDetectorName`` and
        ``inputs``. It is copied; later changes do not affect the result.
    banks:
        Values of ``NeXusDetectorName``, one per bank.
    inputs:
        Keys whose values each call of the returned function supplies. Keys that
        no output uses are ignored.
    outputs:
        Keys the returned function computes. Sample and background run are
        computed only as far as these need them.
    scheduler:
        Scheduler of every stage. If not given, one that calls the providers one
        after another: esssans' loaders run Python code and slow each other down
        on several threads, and scipp uses several threads within an operation.

    Returns
    -------
    :
        Function from the values of ``inputs`` to the values of ``outputs``.
        Values for keys that are not in ``inputs`` are ignored.

    Raises
    ------
    TypeError
        If ``banks`` is a string.
    ValueError
        If ``banks`` is empty or has duplicates. The returned function raises
        ``ValueError`` if ``WavelengthMask`` is set but ``ReturnEvents`` is
        false, or if ``DimsToKeep`` is not empty.
    """
    if isinstance(banks, str):
        raise TypeError(
            f'iofq_over_banks: banks is the string {banks!r}; give [{banks!r}].'
        )
    if not banks:
        raise ValueError('iofq_over_banks: banks is empty; give at least one bank.')
    if len(set(banks)) != len(banks):
        raise ValueError(f'iofq_over_banks: banks has duplicates: {list(banks)}.')

    if scheduler is None:
        scheduler = sciline.scheduler.NaiveScheduler()
    bank_workflow = workflow.copy()
    bank_workflow.insert(_numerator_contribution)
    run_keys = _run_reads(bank_workflow, inputs, outputs)
    run_stage, final_stage = sciline.prepare_stages(
        bank_workflow,
        inputs=(*inputs, *_MERGE_KEYS, *run_keys),
        outputs=(run_keys, outputs),
        scheduler=scheduler,
    )
    merge_keys = [key for key in final_stage.inputs if key in _MERGE_KEYS]
    # Output of a bank stage -> input of the final stage that receives the sum.
    bank_outputs = {_contribution_key(key): key for key in merge_keys}
    # Values the workflow holds are not set again: each assignment rebuilds the
    # graph of the pipeline, about 30 ms for LoKI. sciline holds a value as the
    # attribute 'value' of its node.
    nodes = bank_workflow.underlying_graph.nodes
    for key, value in run_stage.cached_values().items():
        if key in run_keys and 'value' not in nodes.get(key, {}):
            bank_workflow[key] = value
    stages = []
    for bank in banks:
        one_bank = bank_workflow.copy()
        one_bank[NeXusDetectorName] = bank
        stages.append(
            sciline.Stage(
                one_bank,
                inputs=(*inputs, *run_stage.per_call_outputs),
                outputs=tuple(bank_outputs),
                scheduler=scheduler,
            )
        )

    def run(values: Mapping[Key, Any]) -> dict[Key, Any]:
        call = {
            **_select(values, inputs),
            **run_stage.run(_select(values, run_stage.inputs)),
        }
        sums: dict[Key, sc.DataArray] = {}
        for stage in stages:
            for key, value in stage.run(_select(call, stage.inputs)).items():
                merge_key = bank_outputs[key]
                # The first contribution is copied: a bank's stage may hold it, and
                # esssans divides the numerator in place where it is a view of it.
                sums[merge_key] = (
                    merge_contributions(sums[merge_key], value)
                    if merge_key in sums
                    else value.copy()
                )
        return final_stage.run(_select({**call, **sums}, final_stage.inputs))

    return run


def _run_reads(
    workflow: sciline.Pipeline, inputs: tuple[Key, ...], outputs: tuple[Key, ...]
) -> tuple[Key, ...]:
    """
    Keys that ``outputs`` need given ``inputs``, that do not depend on
    ``NeXusDetectorName``, and that a provider depending on it reads: what the
    banks and the final stage read of the run.
    """
    needed = sciline.Stage(workflow, inputs=inputs, outputs=outputs).keys
    reads = sciline.Stage(workflow, inputs=(NeXusDetectorName,), outputs=outputs)
    return tuple(k for k in reads.cached if k in needed and k not in inputs)


def _contribution_key(merge_key: Key) -> Key:
    run, part = get_args(merge_key)
    return _NumeratorContribution[run] if part is Numerator else merge_key


def _select(values: Mapping[Key, Any], keys: tuple[Key, ...]) -> dict[Key, Any]:
    """The values of ``keys``; ``Stage.run`` requires exactly its inputs."""
    return {key: values[key] for key in keys if key in values}
