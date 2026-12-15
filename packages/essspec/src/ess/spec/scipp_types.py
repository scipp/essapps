# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Scipp contributors (https://github.com/scipp)
"""
Field types of scipp objects, for the outputs of a spec. In a module of their
own, so that a spec module that needs no scipp does not import it.
"""

from typing import Annotated

import scipp as sc
from pydantic import AfterValidator


def _scalar(value: sc.Variable) -> sc.Variable:
    if value.ndim:
        raise ValueError(f'expected a scalar, got a variable of sizes {value.sizes}')
    return value


ScalarVariable = Annotated[sc.Variable, AfterValidator(_scalar)]
"""
A 0-d ``Variable``, such as a temperature or a time, which a client can show
as text. A model with such a field needs ``arbitrary_types_allowed``.
"""
