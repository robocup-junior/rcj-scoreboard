"""Several reminders per kind in the planner: defaults, own list, minimum, one-off times (S16, S26)."""

import pytest

from core import reminders
from core.models import NotificationSettings
from core.notifications.planner import plan_tournament
from core.notifications.views import reminder_defaults
from core.tests.test_notifications_planner import at, deliveries, raw, world  # noqa: F401

pytestmark = pytest.mark.django_db


def plan(w, now):
    return plan_tournament(w.tournament, now)


def set_plan(w, **plan_):
    raw(NotificationSettings.objects.filter(pk=w.conf.pk)).update(reminder_plan=plan_)
    w.conf.refresh_from_db()


def test_the_defaults_are_the_decided_ones():
    assert reminders.DEFAULTS == {
        "briefing": (1440, 360, 15),
        "shift": (12,),
        "match": (15, 10, 5),
    }
    plan_ = reminder_defaults()
    assert plan_["offsets"] == {"briefing": [1440, 360, 15], "shift": [12], "match": [15, 10, 5]}
    assert plan_["minimum"] == {} and plan_["once"] == {}


def test_without_a_plan_the_old_single_lead_time_still_applies(world):  # noqa: F811
    plan(world, at(8))
    plan(world, at(13, 29))
    assert not deliveries("reminder")
    plan(world, at(13, 30))
    assert deliveries("reminder").count() == 1


def test_a_match_gets_three_reminders_at_15_10_and_5_minutes(world):  # noqa: F811
    set_plan(world, offsets=reminder_defaults()["offsets"])
    plan(world, at(8))
    plan(world, at(13, 44))
    assert not deliveries("reminder")
    plan(world, at(13, 45))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 49))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 50))
    plan(world, at(13, 50))
    assert deliveries("reminder").count() == 2
    plan(world, at(13, 55))
    plan(world, at(13, 56))
    assert deliveries("reminder").count() == 3
    keys = list(deliveries("reminder").values_list("dedupe_key", flat=True))
    assert len(set(keys)) == 3


def test_reminders_that_fall_due_together_go_out_once(world):  # noqa: F811
    set_plan(world, offsets=reminder_defaults()["offsets"])
    plan(world, at(8))
    plan(world, at(13, 56))  # all three are overdue
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 57))
    assert deliveries("reminder").count() == 1


def test_a_team_can_set_its_own_reminders(world):  # noqa: F811
    set_plan(world, offsets=reminder_defaults()["offsets"])
    world.home.reminder_minutes = [60]
    world.home.save(update_fields=["reminder_minutes"])
    plan(world, at(8))
    plan(world, at(13, 0))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 45))  # the host's 15 minutes does not apply to this team
    assert deliveries("reminder").count() == 1


def test_the_minimum_is_added_to_a_teams_own_list(world):  # noqa: F811
    set_plan(world, offsets={"match": [15]}, minimum={"match": [5]})
    world.home.reminder_minutes = [60]
    world.home.save(update_fields=["reminder_minutes"])
    plan(world, at(8))
    plan(world, at(13, 0))
    assert deliveries("reminder").count() == 1
    plan(world, at(13, 55))
    assert deliveries("reminder").count() == 2  # the 5-minute minimum, though the team dropped it


def test_effective_unions_the_minimum_and_ignores_a_team_list_for_other_kinds():
    class Conf:
        reminder_plan = {
            "offsets": {"match": [15, 10], "shift": [12]},
            "minimum": {"match": [5], "shift": [3]},
        }

    assert reminders.effective(Conf, "match") == [15, 10, 5]
    assert reminders.effective(Conf, "match", [30]) == [30, 5]
    assert reminders.effective(Conf, "shift", [30]) == [12, 3]  # only matches have own lists
    assert reminders.effective(Conf, "briefing") is None

    class Empty:
        reminder_plan = {}

    assert reminders.effective(Empty, "match", [30]) == [30]
    assert reminders.effective(Empty, "shift") is None


def test_a_one_off_event_reminds_at_a_fixed_time(world):  # noqa: F811
    from core.models import TeamEvent

    event = TeamEvent.objects.create(
        tournament=world.tournament,
        name="Opening ceremony",
        kind="ceremony",
        starts_at=at(9, 0, day=1),
        ends_at=at(9, 30, day=1),
        visibility="published",
    )
    set_plan(world, once={str(event.pk): [at(18, 0).isoformat()]})
    plan(world, at(8))
    plan(world, at(17, 59))
    assert not deliveries("reminder").filter(dedupe_key__contains=f"event:{event.pk}")
    plan(world, at(18, 0))
    assert deliveries("reminder").filter(dedupe_key__contains=f"event:{event.pk}").count() == 1


def test_parse_rows_reads_numbers_and_units_and_refuses_nonsense():
    from django.http import QueryDict

    post = QueryDict("x__value=1&x__unit=days&x__value=6&x__unit=hours&x__value=&x__unit=minutes")
    assert reminders.parse_rows(post, "x") == [1440, 360]
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=abc&x__unit=minutes"), "x")
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=99&x__unit=days"), "x")
    assert reminders.describe(1440) == "1 day" and reminders.describe(90) == "90 minutes"
