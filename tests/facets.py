"""Facets: one test checks several behaviours in turn, so the per-test cost is paid once.

Every facet runs in a savepoint that is rolled back at its end, so what one facet writes never
reaches the next.

**Write a scenario.** A facet is a function (or method) named ``facet_*`` that takes fixtures by
name, as a test does. A scenario runs them:

    class TestPregame(Scenario, shared=("stage", "team")):   # every facet_* method
        def facet_a_plain_save_records_no_match(self, inspector_client, stage, team): ...

        @pytest.mark.parametrize("case", ["third_team", "reported"])
        def facet_refused_matches(self, inspector_client, stage, team, case): ...

    test_people = scenario("host_client", "tournament")      # every facet_* of this module
    test_todo = scenario("host", facets=[facet_a, facet_b])  # only these

* ``shared`` fixtures are built once. After each facet the runner puts them back (rows, dicts,
  lists and plain objects made in tests, and a client's cookies) and reads the rows again.
* Every other fixture a facet names is built inside the facet and torn down with it.
* What a facet patches through ``monkeypatch`` or ``settings`` ends with the facet.
* A facet may carry ``parametrize`` and ``usefixtures`` marks, no others: put ``sweep`` or
  ``django_db`` on the scenario.
* Every failing facet is reported under its name; the others still run.
* A ``facet_*`` or ``_case_*`` function that nothing runs fails the collection of its module.

**A step inside a test:** ``with facet("name", *reload):`` runs a block, or a case of a loop, as
a facet. Rows and clients in ``reload`` are read again afterwards (a client gets its cookies
back), and the outbox is empty at the start. A failure says so in its message (``[facet name]
...``; without a name, the file and line of its ``with``).

**Building blocks** of the scenario runner, also usable alone:

* ``with facet(request, *reload) as get:`` also builds fixtures inside the facet:
  ``get("team")`` builds the fixture and the facet tears it down at its end. Fixtures already
  set up stay, ``monkeypatch`` among them, so what a facet patches through ``get`` leaks into
  the next: use ``patched()``.
* ``with patched() as p:`` a monkeypatch and settings (``p.monkeypatch``, ``p.settings``) of the
  facet's own.
* ``cases(names, values)`` gives the keyword arguments of each case of a ``parametrize``.
"""

import ast
import copy
import inspect
import sys
import types
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.cache import cache
from django.db import connection, models, transaction
from django.test import Client

from tests.audit_guard import check_before_rollback, forget_unbumped


def _reload(obj, depth=0):
    if isinstance(obj, models.Model) and obj.pk is not None:
        obj.refresh_from_db()
    elif depth < 2 and not isinstance(obj, Client):
        if isinstance(obj, dict):
            obj = obj.values()
        elif hasattr(obj, "__dict__") and not callable(obj):
            obj = vars(obj).values()
        if isinstance(obj, list | tuple | set | type({}.values())):
            for item in obj:
                _reload(item, depth + 1)


def _is_reload(obj):
    return isinstance(obj, models.Model | Client | dict | list | SimpleNamespace)


def _say(error, label):
    """Put the facet's name into the failure message itself."""
    if isinstance(error, AssertionError) and error.args and isinstance(error.args[0], str):
        error.args = (f"[facet {label}] {error.args[0]}", *error.args[1:])
    else:
        error.add_note(f"facet: {label}")


def facet(*args, name=None):
    """See the module docstring. ``args``: an optional ``request``, an optional name (a string, or
    the values of the loop case), then the rows and clients to reload."""
    caller = sys._getframe(1)
    request = None
    if args and isinstance(args[0], pytest.FixtureRequest):
        request, args = args[0], args[1:]
    if args and not _is_reload(args[0]):  # a case of a loop: a name, or the values of the case
        name, args = args[0], args[1:]
    if name is None or name == ():
        name = f"{caller.f_code.co_filename.rsplit('/', 1)[-1]}:{caller.f_lineno}"
    label = name if isinstance(name, str) else repr(name)
    return _facet(request, label, args)


def forget_cached_state():
    """Drop what outlives a rollback: the cache and the site address held in the process."""
    from core import site_address

    cache.clear()
    site_address.forget()


@contextmanager
def _facet(request, label, reload):
    __tracebackhide__ = True
    started = set(request._fixture_defs) if request is not None else ()
    if hasattr(mail, "outbox"):
        del mail.outbox[:]
    forget_cached_state()
    clients = [(obj, copy.deepcopy(dict(obj.cookies))) for obj in reload if isinstance(obj, Client)]

    def get(fixture):
        value = request.getfixturevalue(fixture)
        if fixture == "caplog":
            value.clear()
        return value

    atomic = transaction.atomic()
    atomic._from_testcase = True  # as Django's TestCase marks its own, so durable blocks may nest
    try:
        with atomic:
            yield get
            check_before_rollback()
            transaction.set_rollback(True)
    except (Exception, pytest.fail.Exception) as error:
        forget_unbumped()  # reported here at the latest, not in the next facet
        _say(error, label)
        raise
    finally:
        if request is not None:
            # shortcut: pytest's private fixture cache is the only way to build a function
            # fixture again; tests/test_facets.py fails if a pytest upgrade changes it.
            for fixture in reversed(list(request._fixture_defs)):
                if fixture not in started:
                    request._fixture_defs.pop(fixture).finish(request)
        for client, cookies in clients:  # a login made in the block went with its session row
            client.cookies.clear()
            client.cookies.update(cookies)
        for obj in reload:
            _reload(obj)


@contextmanager
def patched():
    """A monkeypatch and settings of the facet's own: the test-wide ones also carry the autouse
    fixtures' patches, so they are never undone between facets."""
    from pytest_django.fixtures import SettingsWrapper

    settings = SettingsWrapper()
    try:
        with pytest.MonkeyPatch.context() as monkeypatch:
            yield SimpleNamespace(monkeypatch=monkeypatch, settings=settings)
    finally:
        settings.finalize()


def cases(names, values):
    """The keyword arguments of each case of a ``parametrize`` (for tests merged into facets)."""
    from _pytest.mark.structures import ParameterSet

    names = [n.strip() for n in names.split(",")] if isinstance(names, str) else list(names)
    for value in values:
        if isinstance(value, ParameterSet):
            if value.marks:
                raise ValueError(f"facets cannot keep the marks of a case: {value.marks}")
            value = value.values
        elif len(names) == 1:
            value = (value,)
        yield dict(zip(names, value, strict=True))


class Scenario:
    """A test class whose ``facet_*`` methods run as one test (see the module docstring)."""

    def __init_subclass__(cls, shared=(), **kwargs):
        super().__init_subclass__(**kwargs)
        if not cls.__name__.startswith("Test"):
            raise TypeError(f"{cls.__name__}: pytest collects only classes named Test*")

        def test_facets(self, request, **fixtures):
            __tracebackhide__ = True
            names = [name for name in dir(self) if name.startswith("facet_")]
            names.sort(key=lambda name: getattr(self, name).__code__.co_firstlineno)
            run_scenario(request, [getattr(self, name) for name in names], fixtures)

        test_facets.__signature__ = _signature("self", "request", *shared)
        cls.test_facets = test_facets


def scenario(*shared, facets=None):
    """``test_name = scenario("tournament", facets=[...])``: a test that runs ``facets``, or every
    ``facet_*`` function of the module that no other scenario lists."""

    def test_facets(request, **fixtures):
        __tracebackhide__ = True
        run_scenario(request, _facets_of(test_facets, request.module), fixtures)

    test_facets.__signature__ = _signature("request", *shared)
    test_facets.scenario_facets = facets
    return test_facets


def _signature(*names):
    kind = inspect.Parameter.POSITIONAL_OR_KEYWORD
    return inspect.Signature([inspect.Parameter(name, kind) for name in names])


def _scenarios(module):
    """The ``scenario()`` tests of ``module``, by name."""
    return {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, types.FunctionType) and hasattr(value, "scenario_facets")
    }


def _facets_of(test, module):
    """The facets the ``scenario()`` test ``test`` of ``module`` runs."""
    if test.scenario_facets is not None:
        return list(test.scenario_facets)
    listed = {
        facet for other in _scenarios(module).values() for facet in other.scenario_facets or ()
    }
    return [
        function
        for name, function in vars(module).items()
        if name.startswith("facet_")
        and isinstance(function, types.FunctionType)
        and function.__module__ == module.__name__
        and function not in listed
    ]


def run_scenario(request, facets, shared, report=None):
    """Run each case of each facet in turn; ``report(label, error)`` is told of each failure."""
    __tracebackhide__ = True
    if not connection.in_atomic_block:
        raise RuntimeError("A scenario rolls its facets back: it cannot run with transaction=True")
    todo = [(facet, *case) for facet in facets for case in _marked_cases(facet)]
    if not todo:
        raise AssertionError("This scenario runs no facet")
    _one_login(shared)
    if report is None:
        subtests = request.getfixturevalue("subtests")

        # Only failures and skips: a passed subtest would count its time twice in the junit file.
        def report(label, error):
            __tracebackhide__ = True
            with subtests.test(label):
                raise error

    # What is set up now, asked for or not (a stage brings its league and tournament).
    started = [
        definition.cached_result[0]
        for definition in request._fixture_defs.values()
        if definition.scope == "function" and definition.cached_result
    ]
    put_back, rows = _snapshot([*started, *shared.values()])
    for index, (function, label, given, used) in enumerate(todo):
        if index:
            for row in rows:
                row.refresh_from_db()
        try:
            with _own_patches(started), _facet(request, label, ()) as get:
                known = {"request": request, **shared, **given}
                for name in used:
                    get(name)
                arguments = {
                    name: known[name] if name in known else get(name)
                    for name, parameter in inspect.signature(function).parameters.items()
                    if parameter.default is parameter.empty
                }
                function(**{**arguments, **given})
        except (Exception, pytest.fail.Exception, pytest.skip.Exception) as error:
            report(label, error)
        finally:
            put_back()


def _one_login(shared):
    """Two shared fixtures that sign in the same client leave only the last login."""
    logins = {}
    for name, value in shared.items():
        if isinstance(value, Client) and name != "client":
            logins.setdefault(id(value), []).append(name)
    for names in logins.values():
        if len(names) > 1:
            raise ValueError(f"{names} sign in one client: share at most one of them")


def _marked_cases(function):
    """``(label, parametrized arguments, usefixtures names)`` of each case of a facet."""
    todo, used = [("", {})], []
    for mark in getattr(function, "pytestmark", []):
        if mark.name == "usefixtures":
            used += mark.args
        elif mark.name == "parametrize":
            rows = list(_parametrized(*mark.args, **mark.kwargs))
            if not rows:
                raise ValueError(f"{function.__name__} is parametrized with no case")
            todo = [(f"{a}-{b}".strip("-"), {**x, **y}) for b, y in rows for a, x in todo]
        else:
            raise ValueError(f"{function.__name__}: a facet cannot carry the mark {mark.name}")
    return [
        (function.__name__ + (f"[{case}]" if case else ""), given, used) for case, given in todo
    ]


def _parametrized(argnames, argvalues, indirect=False, ids=None, scope=None):
    """``(id, arguments)`` of each case of a ``parametrize`` mark."""
    if indirect:
        raise ValueError("A facet cannot be parametrized indirectly")
    argvalues = list(argvalues)
    for index, given in enumerate(cases(argnames, argvalues)):
        label = (
            getattr(argvalues[index], "id", None) if isinstance(argvalues[index], tuple) else None
        )
        if label is None and ids is not None and not callable(ids):
            label = ids[index]
        if label is None:
            plain = str | int | float | bool | None
            label = "-".join(
                str(value) if isinstance(value, plain) else f"{name}{index}"
                for name, value in given.items()
            )
        yield str(label), given


@contextmanager
def _own_patches(started):
    """Undo at the end only what the block patches through a monkeypatch or settings that was set
    up before it (the autouse fixtures' patches stay)."""
    from pytest_django.fixtures import SettingsWrapper

    def undo(patcher, finish, before):
        finish()
        vars(patcher).update(before)

    with ExitStack() as stack:
        for value in started:
            if isinstance(value, pytest.MonkeyPatch | SettingsWrapper):
                finish = value.undo if isinstance(value, pytest.MonkeyPatch) else value.finalize
                stack.callback(undo, value, finish, dict(vars(value)))
                vars(value).update(vars(type(value)()))  # starts with nothing to undo
        yield


def _snapshot(values):
    """``(put_back, rows)``: a function that puts everything reachable from ``values`` back to its
    state in memory now, and the saved rows among it."""
    undo, rows, seen = [], [], set()

    def keep(state):
        before = dict(state)

        def restore():
            state.clear()
            state.update(before)

        undo.append(restore)

    def visit(value):
        if id(value) in seen:
            return
        seen.add(id(value))
        if isinstance(value, models.Model):
            keep(vars(value))
            if value.pk is not None:
                rows.append(value)
        elif isinstance(value, Client):
            keep(vars(value))
            keep(value.defaults)
            cookies = copy.deepcopy(dict(value.cookies))  # a login changes one in place

            def restore():
                value.cookies.clear()
                value.cookies.update(copy.deepcopy(cookies))

            undo.append(restore)
        elif isinstance(value, dict):
            keep(value)
            for item in list(value.values()):
                visit(item)
        elif isinstance(value, list):
            before = list(value)
            undo.append(lambda: value.__setitem__(slice(None), before))
            for item in before:
                visit(item)
        elif isinstance(value, set):
            before = set(value)
            undo.append(lambda: (value.clear(), value.update(before)))
            for item in before:
                visit(item)
        elif isinstance(value, tuple | frozenset):
            for item in value:
                visit(item)
        elif isinstance(value, SimpleNamespace) or (
            "tests" in type(value).__module__.split(".") and hasattr(value, "__dict__")
        ):
            visit(vars(value))  # a world object

    for value in values:
        visit(value)
    return lambda: [restore() for restore in undo], rows


# --- a facet that nothing runs --------------------------------------------------------------


def facets_not_run(module) -> list[str]:
    """What would be lost without a failure in the test module ``module``: its ``facet_*`` and
    ``_case_*`` functions that no scenario runs and no code names, and its scenarios that pytest
    does not collect."""
    run, found, lost = set(), {}, []
    scenarios = _scenarios(module)
    for name, test in scenarios.items():
        run.update(_facets_of(test, module))
        if not name.startswith("test"):
            lost.append(f"{name} (pytest collects only functions named test*)")
    if sum(test.scenario_facets is None for test in scenarios.values()) > 1:
        lost.append("two scenarios without facets=[...] would each run every facet of the module")
    for name, value in vars(module).items():
        members = {name: value}
        if inspect.isclass(value) and value.__module__ == module.__name__:
            members = vars(value)
            if issubclass(value, Scenario):
                run.update(f for n, f in members.items() if n.startswith("facet_"))
        for key, function in members.items():
            if (
                key.startswith(("facet_", "_case_"))
                and isinstance(function, types.FunctionType)
                and function.__module__ == module.__name__
            ):
                found[function] = function.__qualname__
    left = {function: name for function, name in found.items() if function not in run}
    if left:
        named = set()
        with open(module.__file__, encoding="utf-8") as source:
            for node in ast.walk(ast.parse(source.read())):
                if isinstance(node, ast.Name):
                    named.add(node.id)
                elif isinstance(node, ast.Attribute):
                    named.add(node.attr)
        lost += [name for function, name in left.items() if function.__name__ not in named]
    return lost


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    report = yield
    if (
        isinstance(collector, pytest.Module)
        and report.passed
        and (lost := facets_not_run(collector.obj))
    ):
        report.outcome = "failed"
        report.longrepr = "No scenario runs these (see tests/facets.py):\n  " + "\n  ".join(lost)
    return report
