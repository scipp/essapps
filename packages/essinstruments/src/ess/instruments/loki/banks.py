# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
One I(Q) over several detector banks of an esssans workflow.

Each bank runs the unchanged workflow with its own ``NeXusDetectorName`` up to
``BinnedQ[run, part]``, the numerator and denominator in Q and wavelength. The
contributions of all banks are summed, and a final stage, the workflow without
a detector name, computes the outputs from the sums. The sums are taken before
the monitor term because that term is the same for all banks: the final stage
multiplies it in once, so its variance enters once and not once per bank.

A numerator contribution is a histogram unless ``ReturnEvents`` is true.
Between calls, each bank holds its contributions that do not depend on the
inputs of a call, and the final stage holds such monitor terms. These are
histograms in Q and wavelength or smaller; events are held only if
``ReturnEvents`` is true.

A value that differs between banks, such as the direct beam, goes in
``per_bank``. I(Qx, Qy) is not computed.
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
    NeXusDetectorName,
    Numerator,
    ReturnEvents,
    RunType,
    SampleRun,
    WavelengthBins,
)
from ess.sans.workflow import merge_contributions

Key = Any

_MERGE_KEYS = tuple(
    BinnedQ[run, part]
    for run in (SampleRun, BackgroundRun)
    for part in (Numerator, Denominator)
)


class NumeratorContribution(sciline.Scope[RunType, sc.DataArray], sc.DataArray):
    """``BinnedQ[RunType, Numerator]`` of one bank, a histogram unless
    ``ReturnEvents`` is true."""


def numerator_contribution(
    binned: BinnedQ[RunType, Numerator],
    return_events: ReturnEvents,
    wavelength_bins: WavelengthBins,
) -> NumeratorContribution[RunType]:
    """Histogram of the numerator in Q and wavelength, or its events."""
    if return_events:
        return NumeratorContribution[RunType](binned)
    return NumeratorContribution[RunType](binned.hist(wavelength=wavelength_bins))


def iofq_over_banks(
    workflow: sciline.Pipeline,
    banks: Sequence[str],
    *,
    per_bank: Mapping[str, Mapping[Key, Any]] | None = None,
    inputs: tuple[Key, ...] = (),
    outputs: tuple[Key, ...] = (BackgroundSubtractedIofQ,),
) -> Callable[[Mapping[Key, Any]], dict[Key, Any]]:
    """
    Returns a function that computes ``outputs`` from the sums over ``banks``.

    Parameters
    ----------
    workflow:
        esssans workflow with all parameters set except ``NeXusDetectorName`` and
        ``inputs``. It is copied; later changes do not affect the result.
    banks:
        Values of ``NeXusDetectorName``, one per bank.
    per_bank:
        Values set only in the workflow of one bank, by bank, for example
        ``{'loki_detector_0': {DirectBeam: curve}}``.
    inputs:
        Keys whose values each call of the returned function supplies.
    outputs:
        Keys the returned function computes. Sample and background run are
        computed only as far as these need them.

    Returns
    -------
    :
        Function from the values of ``inputs`` to the values of ``outputs``.
        Values for keys that are not in ``inputs`` are ignored.

    Raises
    ------
    ValueError
        If ``banks`` is empty or has duplicates, or ``per_bank`` has a bank that
        is not in ``banks``.
    """
    if not banks:
        raise ValueError('iofq_over_banks: banks is empty; give at least one bank.')
    if len(set(banks)) != len(banks):
        raise ValueError(f'iofq_over_banks: banks has duplicates: {list(banks)}.')
    per_bank = per_bank or {}
    if unknown := set(per_bank) - set(banks):
        raise ValueError(
            f'iofq_over_banks: per_bank has banks that are not in banks: '
            f'{sorted(unknown)}.'
        )

    final_stage = sciline.Stage(
        workflow, inputs=(*inputs, *_MERGE_KEYS), outputs=outputs
    )
    merge_keys = [key for key in final_stage.inputs if key in _MERGE_KEYS]
    # Output of a bank stage -> input of the final stage that receives the sum.
    bank_outputs = {_contribution_key(key): key for key in merge_keys}
    stages = []
    for bank in banks:
        bank_workflow = workflow.copy()
        bank_workflow.insert(numerator_contribution)
        bank_workflow[NeXusDetectorName] = bank
        for key, value in per_bank.get(bank, {}).items():
            bank_workflow[key] = value
        stages.append(
            sciline.Stage(bank_workflow, inputs=inputs, outputs=tuple(bank_outputs))
        )

    def run(values: Mapping[Key, Any]) -> dict[Key, Any]:
        sums: dict[Key, sc.DataArray] = {}
        for stage in stages:
            for key, value in stage.run(_select(values, stage.inputs)).items():
                merge_key = bank_outputs[key]
                sums[merge_key] = (
                    merge_contributions(sums[merge_key], value)
                    if merge_key in sums
                    else value
                )
        return final_stage.run({**_select(values, final_stage.inputs), **sums})

    return run


def _contribution_key(merge_key: Key) -> Key:
    run, part = get_args(merge_key)
    return NumeratorContribution[run] if part is Numerator else merge_key


def _select(values: Mapping[Key, Any], keys: tuple[Key, ...]) -> dict[Key, Any]:
    """The values of ``keys``; ``Stage.run`` requires exactly its inputs."""
    return {key: values[key] for key in keys if key in values}
