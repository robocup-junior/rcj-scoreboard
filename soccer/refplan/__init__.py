"""The in-app referee planner (#382): OR-Tools CP-SAT behind a switch.

OR-Tools is imported lazily, so a missing or broken install never stops the site from
booting; the planner page asks :func:`solver_status` and hides itself with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.utils.translation import gettext as _


@dataclass(frozen=True)
class SolverStatus:
    available: bool
    # Why the planner is unavailable (empty when it is available); shown to the host.
    reason: str = ""
    version: str = ""


def solver_status() -> SolverStatus:
    """Whether the planner can run here: switched on and OR-Tools importable."""
    if not settings.REFEREE_SOLVER_ENABLED:
        return SolverStatus(False, _("The referee planner is switched off on this server."))
    try:
        import ortools
        from ortools.sat.python import cp_model  # noqa: F401
    except Exception as exc:  # a missing wheel, a broken shared library, ...
        return SolverStatus(
            False,
            _("The solver library (OR-Tools) could not be loaded: %(problem)s") % {"problem": exc},
        )
    return SolverStatus(True, version=ortools.__version__)


def quick_solver_status() -> SolverStatus:
    """:func:`solver_status` without importing OR-Tools, for the page's GET.

    Importing OR-Tools loads its native libraries: about a second on a warm machine, far more
    in a small container, and once per worker. A page view must not pay that; it only checks
    the switch and that the package is installed. A broken install shows up when a plan is
    run, which uses :func:`solver_status`.
    """
    if not settings.REFEREE_SOLVER_ENABLED:
        return solver_status()
    from importlib.metadata import PackageNotFoundError, version
    from importlib.util import find_spec

    try:
        if find_spec("ortools") is None:
            return solver_status()
        return SolverStatus(True, version=version("ortools"))
    except PackageNotFoundError, ImportError, ValueError:
        return solver_status()
