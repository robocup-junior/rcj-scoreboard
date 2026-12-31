"""A3: a tournament's timed work fails several runs in a row (``core.site_tasks.timed_work``,
counted by ``generate_regular_notifications.run_timed_work``)."""

import datetime

import pytest
from django.utils import timezone

from core.management.commands import generate_regular_notifications as command
from core.site_tasks.limits import SiteRules, rules
from core.site_tasks.timed_work import tasks

pytestmark = pytest.mark.django_db

RUN = datetime.timedelta(minutes=5)


def _broken(tournament, now):
    raise RuntimeError("broken data")


def _fine(tournament, now):
    pass


def _runs(monkeypatch, tournament, start, count, step=_broken):
    monkeypatch.setattr(command, "STEPS", (("bed changes", step),))
    for n in range(count):
        command.run_timed_work(tournament.pk, start + n * RUN)


def _keys(now, site_rules=None):
    return [item.key for item in tasks(now, site_rules or rules())]


@pytest.mark.parametrize(("failed", "shown"), [(2, False), (3, True)])
def test_the_item_appears_at_the_limit_of_failed_runs_in_a_row(
    monkeypatch, tournament, failed, shown
):
    start = timezone.now()
    _runs(monkeypatch, tournament, start, failed)
    expected = [f"timed_work:{tournament.pk}:{start.isoformat()}"] if shown else []
    assert _keys(start + failed * RUN) == expected


def test_a_run_where_every_step_works_ends_the_streak_and_a_new_one_is_a_new_case(
    monkeypatch, tournament
):
    start = timezone.now()
    _runs(monkeypatch, tournament, start, 3)
    [first] = _keys(start)
    _runs(monkeypatch, tournament, start + 3 * RUN, 1, step=_fine)
    assert _keys(start + 4 * RUN) == []
    _runs(monkeypatch, tournament, start + 5 * RUN, 2)
    assert _keys(start + 7 * RUN) == []  # the count started again
    _runs(monkeypatch, tournament, start + 7 * RUN, 1)
    [second] = _keys(start + 8 * RUN)
    assert second != first


@pytest.mark.parametrize("why", ["switched off", "archived"])
def test_no_item_when_switched_off_or_for_an_archived_tournament(monkeypatch, tournament, why):
    start = timezone.now()
    _runs(monkeypatch, tournament, start, 3)
    site_rules = rules()
    if why == "switched off":
        site_rules = SiteRules({})
    else:
        tournament.is_archived = True
        tournament.save()
    assert _keys(start, site_rules) == []
