"""S0 of the referee planner (#382): OR-Tools is installed and the switch works."""

import builtins

from soccer.refplan import solver_status


def test_cp_sat_solves_a_tiny_model():
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    x, y = model.new_bool_var("x"), model.new_bool_var("y")
    model.add(x + y <= 1)
    model.maximize(x + 2 * y)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    assert solver.solve(model) == cp_model.OPTIMAL
    assert (solver.value(x), solver.value(y)) == (0, 1)


def test_the_planner_is_available_by_default():
    status = solver_status()
    assert status.available and status.reason == "" and status.version


def test_the_switch_hides_the_planner_with_a_reason(settings):
    settings.REFEREE_SOLVER_ENABLED = False
    status = solver_status()
    assert not status.available and "switched off" in status.reason


def test_a_failed_import_hides_the_planner_with_the_reason(monkeypatch):
    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name.startswith("ortools"):
            raise ImportError("libortools.so: wrong ELF class")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)
    status = solver_status()
    assert not status.available and "wrong ELF class" in status.reason
