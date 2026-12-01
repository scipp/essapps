# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
The batches of a workspace as a web page: a JSON API in FastAPI (:mod:`.api`)
and one page of plain JavaScript in ``static/``; and a launch page of the
workspaces of a root folder (:mod:`.launch`), which
``python -m ess.batch.web MODULE:APP ROOT`` serves. It needs the extra ``web``.
See ``README.md`` next to this file.
"""

from .api import create_app, serve
from .launch import Launcher, create_launch_app
from .page import Page
from .pages import Pages, pages_of

__all__ = [
    'Launcher',
    'Page',
    'Pages',
    'create_app',
    'create_launch_app',
    'pages_of',
    'serve',
]
