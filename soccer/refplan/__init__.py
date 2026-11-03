"""The in-app referee planner (#382): OR-Tools CP-SAT behind a switch.

OR-Tools is imported lazily, so a missing or broken install never stops the site from
booting; the planner page asks :func:`solver_status` and hides itself with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class SolverStatus:
    available: bool
    # Why the planner is unavailable (empty when it is available); shown to the host.
    reason: str = ""
    version: str = ""


def solver_status() -> SolverStatus:
    """Whether the planner can run here: switched on and OR-Tools importable."""
    if not settings.REFEREE_SOLVER_ENABLED:
        return SolverStatus(False, "The referee planner is switched off on this server.")
    try:
        import ortools
        from ortools.sat.python import cp_model  # noqa: F401
    except Exception as exc:  # a missing wheel, a broken shared library, ...
        return SolverStatus(False, f"The solver library (OR-Tools) could not be loaded: {exc}")
    return SolverStatus(True, version=ortools.__version__)
