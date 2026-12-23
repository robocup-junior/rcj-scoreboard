"""Facets: one test checks several behaviours in turn, so the per-test cost is paid once.

Every facet runs in a savepoint that is rolled back at its end, so what one facet writes never
reaches the next. A failing facet says so in its message (``[facet name] ...``; without a name,
the file and line of its ``with``).

* ``with facet("name", *reload):`` a block of a test, or a case of a loop. Rows and clients in
  ``reload`` are read again afterwards (a client gets its cookies back), and the outbox is empty
  at the start.
* ``with facet(request, *reload) as get:`` also builds fixtures inside the facet:
  ``get("team")`` builds the fixture and the facet tears it down at its end (including what it
  depends on: a client's login), so each facet starts from a fresh fixture, as a test of its own
  would. Fixtures already set up stay: those the test asks for in its signature (the module's
  shared ``tournament``...) and those the autouse fixtures started, ``monkeypatch`` among them,
  so what a facet patches through ``get`` leaks into the next: use ``patched()``.
* ``with patched() as p:`` a monkeypatch and settings (``p.monkeypatch``, ``p.settings``) of the
  facet's own.
* ``run_facets(locals(), a, b)`` calls plain functions in turn, each taking fixtures by name
  (``functools.partial`` binds the rest; parameters with a default are not fixtures), signed in as
  the fixtures left the client, as the host for a facet that asks for ``host_client``, or as the
  user for one that asks for a ``volunteer`` user.
* ``cases(names, values)`` gives the keyword arguments of each case of a ``parametrize``.
"""

import copy
import inspect
import sys
import types
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AbstractBaseUser
from django.core import mail
from django.core.cache import cache
from django.db import models, transaction
from django.test import Client

from tests.audit_guard import check_before_rollback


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
    except Exception as error:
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


def _rows(values):
    """The saved model rows among ``values``, also inside the dicts, lists and tuples of them."""
    for value in values:
        if isinstance(value, models.Model):
            if value.pk is not None:
                yield value
        elif isinstance(value, dict):
            yield from _rows(value.values())
        elif isinstance(value, list | tuple):
            yield from _rows(value)
        elif isinstance(value, types.SimpleNamespace):
            yield from _rows(vars(value).values())


def run_facets(fixtures, *facets):
    client = fixtures.get("client")
    signed_in = client and copy.deepcopy(dict(client.cookies))
    for one in facets:
        parameters = inspect.signature(one).parameters
        wanted = [name for name, p in parameters.items() if p.default is p.empty]
        mail.outbox.clear()
        forget_cached_state()
        try:
            with transaction.atomic():
                # Signed in inside: a login drops the previous user's session row.
                if client is not None:
                    client.cookies.clear()
                    client.cookies.update(copy.deepcopy(signed_in))  # a login changes it in place
                    if "host_client" in wanted:
                        client.force_login(fixtures["host"])
                    elif "volunteer" in wanted and isinstance(
                        fixtures.get("volunteer"), AbstractBaseUser
                    ):
                        client.force_login(fixtures["volunteer"])
                one(**{name: fixtures[name] for name in wanted})
                check_before_rollback()
                transaction.set_rollback(True)
        except Exception as error:
            _say(error, getattr(one, "__name__", None) or getattr(one.func, "__name__", "facet"))
            raise
        finally:
            for row in _rows(fixtures.values()):
                row.refresh_from_db()
