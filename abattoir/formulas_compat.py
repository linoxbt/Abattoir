"""Quiet, single-place import of the formulas library.

formulas 1.3.4 emits SyntaxWarnings on Python 3.12 (``is`` with literals) and a
tqdm progress bar on every ``loads``. Neither is actionable, and both pollute
logs and test output, so they are silenced here and nowhere else.
"""

from __future__ import annotations

import os
import warnings

os.environ.setdefault("TQDM_DISABLE", "1")

with warnings.catch_warnings():
    warnings.simplefilter("ignore", SyntaxWarning)
    warnings.simplefilter("ignore", DeprecationWarning)
    import formulas  # noqa: E402

__all__ = ["formulas"]
