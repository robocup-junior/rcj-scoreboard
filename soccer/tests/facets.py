"""Facets: one test checks several behaviours in turn, so the per-test cost is paid once.

Each facet runs in its own savepoint that is rolled back at its end, so what one facet writes
never reaches the next. Objects the block changed in memory (a fixture row it saved) are
reloaded afterwards when passed in.

* ``with facet(request, *reload) as get``: ``get("team")`` builds the fixture inside the facet
  and the facet tears it down at its end (including what it depends on, a client's login, a
  monkeypatch), so every facet starts from a fresh fixture, as a test of its own would.
  Fixtures the test asks for in its signature stay (the module's shared ``tournament``...).
* ``with isolated(*reload)``: the same savepoint for a test that built its world itself.
* ``with patched() as p``: a monkeypatch and settings (``p.monkeypatch``, ``p.settings``) of the facet's own.
"""

import copy
from contextlib import contextmanager
from types import SimpleNamespace

from django.db import models, transaction
from django.test import Client


def _reload(obj, depth=0):
    if isinstance(obj, models.Model) and obj.pk is not None:
        obj.refresh_from_db()
    elif isinstance(obj, Client):
        obj.cookies.pop("messages", None)  # flash messages a facet left unread
    elif depth < 2:
        if isinstance(obj, dict):
            obj = obj.values()
        elif hasattr(obj, "__dict__") and not callable(obj):
            obj = vars(obj).values()
        if isinstance(obj, (list, tuple, set, type({}.values()))):
            for item in obj:
                _reload(item, depth + 1)


@contextmanager
def isolated(*reload):
    from django.core import mail

    atomic = transaction.atomic()
    atomic._from_testcase = True  # as Django's TestCase marks its own, so durable blocks may nest
    if hasattr(mail, "outbox"):
        del mail.outbox[:]
    clients = [(obj, copy.deepcopy(dict(obj.cookies))) for obj in reload if isinstance(obj, Client)]
    try:
        with atomic:
            yield
            transaction.set_rollback(True)
    finally:
        for client, cookies in clients:  # a login made in the block went with its session row
            client.cookies.clear()
            client.cookies.update(cookies)
        for obj in reload:
            _reload(obj)


@contextmanager
def patched():
    """A monkeypatch and settings of the facet's own: the test-wide ones also carry the autouse
    fixtures' patches, so they are never undone between facets."""
    import pytest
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
            value = value.values
        elif len(names) == 1:
            value = (value,)
        yield dict(zip(names, value, strict=True))


@contextmanager
def facet(request, *reload):
    from django.core import mail

    started = set(request._fixture_defs)
    if hasattr(mail, "outbox"):
        del mail.outbox[:]

    def get(name):
        value = request.getfixturevalue(name)
        if name == "caplog":
            value.clear()
        return value

    atomic = transaction.atomic()
    atomic._from_testcase = True  # as Django's TestCase marks its own, so durable blocks may nest
    try:
        with atomic:
            yield get
            transaction.set_rollback(True)
    finally:
        # shortcut: pytest's private fixture cache; the way to build a function fixture again.
        for name in reversed(list(request._fixture_defs)):
            if name not in started:
                request._fixture_defs.pop(name).finish(request)
        for obj in reload:
            _reload(obj)
