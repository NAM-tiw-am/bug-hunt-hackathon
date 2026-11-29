"""Transport package for the Marina app.

The directory name mirrors Option A's ``http`` layer. Python's standard
library also ships an ``http`` package, so this module extends its search path
and re-exports ``HTTPStatus``. That keeps third-party imports such as
``http.client`` working when this directory is on ``sys.path``.
"""

from __future__ import annotations

import importlib.util
import sysconfig
from pathlib import Path

_stdlib_http = Path(sysconfig.get_paths()["stdlib"]) / "http"
if _stdlib_http.is_dir():
    if str(_stdlib_http) not in __path__:
        __path__.append(str(_stdlib_http))
    _spec = importlib.util.spec_from_file_location(
        "_marina_stdlib_http",
        _stdlib_http / "__init__.py",
        submodule_search_locations=[str(_stdlib_http)],
    )
    if _spec is not None and _spec.loader is not None:
        _module = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_module)
        HTTPStatus = _module.HTTPStatus
