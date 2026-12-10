# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""The files and records that the client lists, for the pickers of every page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ess.apps.client import Client
from ess.apps.errors import error_text
from ess.apps.files import Selector
from ess.apps.listing import Listing
from ess.apps.records import Record
from ess.spec import File, FileRef


class SafeListing(Listing):
    """
    A :class:`Listing` that lists no files if the file source raises, and
    then sets :attr:`error`.

    :attr:`revision` starts at 1 and counts each listing whose files or
    failure differ from those of ``previous``.
    """

    error: str | None = None
    """What the file source raised, ``None`` if it raised nothing."""

    def __init__(
        self,
        client: Client,
        previous: SafeListing | None = None,
        *,
        origin: Callable[[Record], str | None] = lambda _: None,
    ) -> None:
        super().__init__(client, previous, origin=origin)
        # A snapshot: a picker may list files later and set :attr:`error`.
        self._shown = (self.listed(Selector()), self.failure)
        self.revision = 1
        if previous is not None:
            self.revision = previous.revision + (self._shown != previous._shown)

    @property
    def failure(self) -> str | None:
        """The message the page shows if the files cannot be listed."""
        return (
            None if self.error is None else f'The files cannot be listed: {self.error}'
        )

    def files(self, marker: File) -> dict[str, FileRef]:
        try:
            return super().files(marker)
        except Exception as error:  # the file source is code of the application
            self.error = error_text(error)
            return {}

    def listed(self, selector: Selector) -> dict[FileRef, dict[str, Any]]:
        try:
            return super().listed(selector)
        except Exception as error:  # the file source is code of the application
            self.error = error_text(error)
            return {}
