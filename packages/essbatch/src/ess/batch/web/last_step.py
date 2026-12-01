# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
What the page of a batch that follows shows of its last step of Follow:
:class:`LastStep`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from ..auto import Step
from ..intake import Intake, step_failure
from ..state import RowState, not_reduced
from . import forms
from .models import Following


class LastStep:
    """
    The outcome of the last step of Follow on each batch, for the page of
    that batch.

    It reports only on a batch that follows now
    (:attr:`~ess.batch.Intake.following`). Callers hold the lock of all pages.

    Parameters
    ----------
    intake:
        The intake that steps.
    interval:
        The seconds between two steps.
    """

    def __init__(self, intake: Intake, interval: float) -> None:
        self._intake = intake
        self._interval = interval
        # By label: the last step that did not raise, and what the last step raised.
        self._steps: dict[str, Step] = {}
        self._failures: dict[str, str] = {}

    def record(self, label: str, outcome: Step | Exception) -> None:
        """Store the ``outcome`` of a step on the batch of ``label``."""
        if isinstance(outcome, Exception):
            self._failures[label] = step_failure(outcome)
        else:
            self._steps[label] = outcome
            self._failures.pop(label, None)

    def forget(self, label: str) -> None:
        """Forget the steps on the batch of ``label``, such as when it is removed."""
        self._steps.pop(label, None)
        self._failures.pop(label, None)

    def _step(self, label: str) -> Step | None:
        """The last step on ``label`` that did not raise, if ``label`` follows."""
        return self._steps.get(label) if label in self._intake.following else None

    def token(self, label: str) -> object:
        """
        A value that changes when what the page of ``label`` shows of Follow
        changes. Compare it, do not read it.
        """
        if label not in self._intake.following:
            return None
        step = self._step(label)
        shown = None if step is None else (len(step.incomplete), step.submit_errors)
        return self._failures.get(label), shown

    def shown(self, label: str) -> Following:
        """Follow, as the page of the batch ``label`` shows it."""
        on = label in self._intake.following
        step = self._step(label)
        return Following(
            on=on,
            row_source=self._intake.row_source(label),
            interval=self._interval,
            failure=self._failures.get(label) if on else None,
            incomplete=0 if step is None else len(step.incomplete),
        )

    def unsubmitted(self, label: str, states: Mapping[str, RowState]) -> dict[str, str]:
        """
        Why Follow could not submit each row that its next step tries again,
        by key. Empty unless the batch ``label`` follows.
        """
        if (step := self._step(label)) is None:
            return {}
        return {
            key: f'Follow could not reduce it: {forms.message(step.submit_errors[key])}'
            for key in not_reduced(states)
            if key in step.submit_errors
        }

    def clear_submit_errors(self, label: str) -> None:
        """
        Forget why Follow could not submit rows of the batch ``label``.

        Called when the page applies settings, since the next step tries
        these rows again with the new settings.
        """
        if (step := self._step(label)) is not None:
            self._steps[label] = replace(step, submit_errors={})
