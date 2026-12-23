"""Two first scorings at once write one rule set version (needs row locks and real threads, so it
cannot share the module's transaction with the other rule service tests)."""

import threading

import pytest
from django.db import connection

from rescue.rules.models import RescueRuleSetVersion
from rescue.rules.service import rule_set_for
from rescue.tests.rules_helpers import rules_stage


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks and real threads")
@pytest.mark.django_db(transaction=True)
def test_two_first_scorings_at_once_write_one_version():
    rule_set, errors, ready = rule_set_for(rules_stage()), [], threading.Barrier(2)

    def worker():
        try:
            ready.wait()
            rule_set.current_version()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert RescueRuleSetVersion.objects.filter(rule_set=rule_set).count() == 1
