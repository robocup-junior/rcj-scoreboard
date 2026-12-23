"""One test, several facets: the fixtures are built once and each facet runs on its own copy.

A facet is a plain function that takes fixtures by name (what a test of its own would take);
parameters with a default are not fixtures (``functools.partial`` binds the rest).
``run_facets(locals(), a, b)`` calls each in turn in a savepoint that is rolled back at its end, so
what one facet writes never reaches the next. Before each facet the fixture rows (also in a dict,
a list or a namespace of them) are reloaded, the outbox and the cache are emptied, and the test
client is signed in as its fixtures left it, or as the host for a facet that asks for
``host_client``, or as the user for a facet that asks for a ``volunteer`` user. A facet that
patches something does it in ``monkeypatch.context()``, which ends with the facet.
"""

import inspect
import types
from contextlib import contextmanager

from django.contrib.auth.models import AbstractBaseUser
from django.core import mail
from django.core.cache import cache
from django.db import models, transaction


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
    signed_in = client and dict(client.cookies)
    for facet in facets:
        parameters = inspect.signature(facet).parameters
        wanted = [name for name, p in parameters.items() if p.default is p.empty]
        if client is not None:
            client.cookies.clear()
            client.cookies.update(signed_in)
            if "host_client" in wanted:
                client.force_login(fixtures["host"])
            elif isinstance(fixtures.get("volunteer"), AbstractBaseUser) and "volunteer" in wanted:
                client.force_login(fixtures["volunteer"])
        mail.outbox.clear()
        cache.clear()
        try:
            with transaction.atomic():
                facet(**{name: fixtures[name] for name in wanted})
                transaction.set_rollback(True)
        finally:
            for row in _rows(fixtures.values()):
                row.refresh_from_db()


@contextmanager
def rolled_back(case=None, *reload):
    """``with rolled_back(case, row):`` runs a block of a loop in a savepoint that is rolled back at
    its end; the ``reload`` rows are read again, and a failure names ``case``."""
    try:
        with transaction.atomic():
            yield
            transaction.set_rollback(True)
    except Exception as error:
        if case is not None:
            error.add_note(f"case: {case}")
        raise
    finally:
        for row in reload:
            row.refresh_from_db()
