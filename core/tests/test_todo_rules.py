"""The settings of the to-dos: which row counts, the pages that edit them, what a save stores."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import ReminderRule
from core.notifications import reminders
from core.setup import todo_rules
from core.setup.todo_rules import TodoKind, TodoRules, Value, save_rule

pytestmark = pytest.mark.django_db

KINDS = (
    TodoKind("t_silent", "No live score", after_s=60, lowest=45, highest=900, unit="the update"),
    TodoKind(
        "t_referees", "Too few referees", before=240, lowest=15, unit="the match", urgent=True
    ),
    TodoKind("t_contact", "A team has no contact"),
    TodoKind("t_mail", "Mail refused", limit=5, lowest=2, highest=50, unit="attempts", site=True),
)


@pytest.fixture(autouse=True)
def kinds(monkeypatch):
    monkeypatch.setattr(todo_rules, "KINDS", (*todo_rules.KINDS, *KINDS))
    todo_rules.kinds.cache_clear()
    yield
    todo_rules.kinds.cache_clear()


def _set(tournament, step, *entries, **where):
    return ReminderRule.objects.create(
        tournament=tournament, category=f"todo.{step}", reminders=list(entries), **where
    )


def test_the_most_specific_row_counts(tournament, league, django_assert_num_queries):
    def seconds():
        return TodoRules.load(tournament).after("t_silent", league).total_seconds()

    assert seconds() == 60
    _set(None, "t_silent", {"after_s": 90})
    assert seconds() == 90
    _set(tournament, "t_silent", {"after_s": 120})
    assert seconds() == 120
    _set(tournament, "t_silent", {"after_s": 5000}, discipline=league.league_type)
    assert seconds() == 900  # kept within the kind's bounds
    _set(tournament, "t_silent", league=league)
    rules = TodoRules.load(tournament)
    with django_assert_num_queries(0):
        assert not rules.on("t_silent", league)
        assert rules.after("t_silent") == timedelta(seconds=120)


def test_a_site_to_do_ignores_tournaments_and_reminders_ignore_to_dos(tournament):
    ReminderRule.objects.filter(tournament=tournament).delete()
    _set(tournament, "t_mail", {"limit": 9})
    ReminderRule.objects.create(tournament=tournament)  # the calendar's wildcard: no reminders
    rules = TodoRules.load(tournament)
    assert rules.limit("t_mail") == 5
    assert rules.on("t_contact")
    assert [r.category for r in reminders.load_rules(tournament)] == [""]


def test_a_value_at_the_default_leaves_no_row(tournament, host):
    save_rule(tournament, "t_referees", Value(True, 60), by=host)
    save_rule(tournament, "t_contact", Value(False, None), by=host)
    assert TodoRules.load(tournament).before("t_referees") == timedelta(hours=1)
    assert not TodoRules.load(tournament).on("t_contact")
    save_rule(tournament, "t_referees", Value(True, 240, True), by=host)
    save_rule(tournament, "t_contact", Value(True, None), by=host)
    assert not ReminderRule.objects.filter(category__startswith="todo.").exists()


def _posted(page):
    form = page.context["form"]
    data = {name: form[name].value() for name in form.fields}
    return {name: value for name, value in data.items() if value not in (False, None)}


def test_hosts_change_their_tournaments_numbers(tournament, host_client, host):
    url = reverse("tournament:todo_settings", args=[tournament.slug])
    page = host_client.get(url)
    data = _posted(page)
    assert "n_t_mail" not in data  # the site's own to-dos are not theirs
    assert (data["n_t_referees"], data["u_t_referees"]) == (4, "hours")
    data |= {"n_t_referees": "90", "u_t_referees": "minutes"}
    del data["on_t_contact"]

    assert host_client.post(url, data | {"n_t_silent": "20"}).status_code == 400
    assert not ReminderRule.objects.filter(category__startswith="todo.").exists()
    assert host_client.post(url, data).status_code == 302
    rules = TodoRules.load(tournament)
    assert rules.before("t_referees") == timedelta(minutes=90)
    assert not rules.on("t_contact")

    assert "Use the default: Too few referees" in host_client.get(url).content.decode()
    assert host_client.post(url, _posted(host_client.get(url)) | {"reset": "t_referees"})
    assert TodoRules.load(tournament).before("t_referees") == timedelta(hours=4)

    stale = host_client.post(url, data | {"n_t_referees": "30"})
    assert stale.status_code == 409
    assert str(host.get_full_name() or host) in stale.content.decode()
    assert stale.context["form"]["n_t_referees"].value() == "30"


def test_site_admins_change_the_defaults(tournament, admin_client):
    url = reverse("core:todo_settings")
    data = _posted(admin_client.get(url)) | {"n_t_mail": "3", "n_t_silent": "2"}
    data["u_t_silent"] = "minutes"
    assert admin_client.post(url, data).status_code == 302
    rules = TodoRules.load(tournament)
    assert rules.limit("t_mail") == 3
    assert rules.after("t_silent") == timedelta(minutes=2)
    entries = LogEntry.objects.get_for_model(ReminderRule)
    assert {e.additional_data["scope"] for e in entries} == {"site"} and entries.count() == 2


def test_a_host_does_not_pin_an_old_default(tournament, host_client):
    """The page showed the site's default, which changed before the host saved another line."""
    url = reverse("tournament:todo_settings", args=[tournament.slug])
    data = _posted(host_client.get(url)) | {"n_t_silent": "90", "u_t_silent": "seconds"}
    _set(None, "t_referees", {"before": 60})
    assert host_client.post(url, data).status_code == 409
