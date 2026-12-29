"""Reminder rules: which rule wins for an item, and what the minimum adds (P-N3)."""

import itertools

import pytest
from django.http import QueryDict

from core.models import ReminderRule
from core.notifications import reminders

ITEM = reminders.Target(
    category="match", discipline="soccer", league_id=5, team_id=7, item_key="soccer.match:12"
)
_ids = itertools.count(1)

# The selectors that make each level, for an item that every one of them matches.
LEVEL_SELECTORS = {
    "item": {"item_key": "soccer.match:12"},
    "team": {"team_id": 7},
    "league": {"league_id": 5},
    "discipline": {"discipline": "soccer"},
    "tournament": {},
}


def rule(before, minimum=(), *, category="match", **selectors):
    return ReminderRule(
        pk=next(_ids),
        tournament_id=1,
        category=category,
        reminders=reminders.as_entries(list(before)),
        minimum=reminders.as_entries(list(minimum)),
        **selectors,
    )


def befores(found):
    return [e["before"] for e in found if "before" in e]


def test_a_lower_rule_may_not_drop_the_minimum():
    rules = [rule([15], [5])]
    below_team = (0, 1, 0, 0, 1)
    assert reminders.check_lower_level(rules, ITEM, [60, 5], below_team) == [60, 5]
    with pytest.raises(reminders.ReminderError):
        reminders.check_lower_level(rules, ITEM, [60], below_team)


def test_parse_rows_reads_numbers_and_units_and_refuses_nonsense():
    post = QueryDict("x__value=1&x__unit=days&x__value=6&x__unit=hours&x__value=&x__unit=minutes")
    assert reminders.parse_rows(post, "x") == [1440, 360]
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=abc&x__unit=minutes"), "x")
    with pytest.raises(reminders.ReminderError):
        reminders.parse_rows(QueryDict("x__value=99&x__unit=days"), "x")
    assert reminders.describe(1440) == "1 day" and reminders.describe(90) == "90 minutes"


# -- the pages: the host's editor and the team's own list (S16, S26), on rules ---------------
# The step-5 editor kept as drawn, writing ReminderRule rows (tournament level per category,
# ``minimum`` on the match rule, fixed times as item rules ``event:<pk>``).

import datetime as dt  # noqa: E402

from django.urls import reverse  # noqa: E402

from core.models import NotificationSettings  # noqa: E402
from core.notifications.views import plan_from_post  # noqa: E402
from core.tests.factories import TeamFactory  # noqa: E402
from tests.audit_guard import unlogged_writes  # noqa: E402


def _url(name, tournament, **kw):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kw})


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Home FC")


def _top(tournament, category):
    return ReminderRule.objects.get(
        tournament=tournament, category=category, team=None, league=None, item_key=""
    )


def _set_top(tournament, category, before, minimum=()):
    ReminderRule.objects.update_or_create(
        tournament=tournament,
        category=category,
        discipline="",
        league=None,
        team=None,
        item_key="",
        defaults={
            "reminders": reminders.as_entries(list(before)),
            "minimum": reminders.as_entries(list(minimum)),
        },
    )


def _befores(entries):
    return [e["before"] for e in entries if "before" in e]


def _team_url(tournament, team):
    return _url("team_reminders", tournament, abbrev=team.league.abbrev, pk=team.pk)


def _team_rule(team):
    return ReminderRule.objects.filter(team=team, category="match").first()


def _team_page(host_client, tournament, team):
    return host_client.get(_url("team_edit", tournament, abbrev=team.league.abbrev, pk=team.pk))


@pytest.mark.django_db
def test_the_hosts_editor_shows_suggestions_saves_refuses_and_resets(host_client, tournament):
    # until saved the page shows the suggested reminders, and the reset button says nothing is saved
    """One shared world for several facets of one scenario; a world costs more than a check."""
    settings = _url("notification_settings", tournament)
    response = host_client.get(settings)
    html = response.content.decode()
    assert "Nothing is saved yet" in html and response.context["reminders_unset"]
    assert "nothing is saved yet, so only what you have typed" in html
    # Match first, then the other categories; the panel reads the suggested rows until saved.
    labels = [label for _key, label in response.context["reminder_categories"]]
    assert labels[0] == "Match" and "Lunch" in labels
    api = _url("setup_reminders", tournament)
    data = host_client.get(api, {"category": "briefing", "level": "everyone"}).json()
    assert data["rows"] == [1440, 360, 15]
    assert host_client.get(api, {"category": "shift"}).json()["rows"] == [12]
    assert not NotificationSettings.objects.filter(tournament=tournament).exists()

    # several reminders and a minimum; saving never switches notifications on
    save = _url("notification_reminders", tournament)
    response = host_client.post(
        save,
        {
            "offsets_match__value": ["20", "10"],
            "offsets_match__unit": ["minutes", "minutes"],
            "offsets_shift__value": ["12"],
            "offsets_shift__unit": ["minutes"],
            "minimum_match__value": ["5"],
            "minimum_match__unit": ["minutes"],
        },
    )
    assert response.status_code == 302
    assert _befores(_top(tournament, "match").reminders) == [20, 10]
    assert _befores(_top(tournament, "match").minimum) == [5]
    assert _top(tournament, "briefing").reminders == []
    assert not NotificationSettings.objects.get(tournament=tournament).enabled

    # the plan from the post is what the planner reads
    post = QueryDict("offsets_shift__value=12&offsets_shift__unit=minutes")
    assert plan_from_post(post, tournament)["offsets"]["shift"] == [12]
    rules = reminders.load_rules(tournament)
    found = reminders.resolve(rules, reminders.Target(category="shift", item_key="shift:1"))
    assert found == [{"before": 12}]

    # a bad row saves nothing
    host_client.post(save, {"offsets_match__value": ["soon"], "offsets_match__unit": ["minutes"]})
    assert _befores(_top(tournament, "match").reminders) == [20, 10]

    # saving keeps one-off times of events the editor did not list (V5-3: it lists 40 events)
    from core.models import TeamEvent

    with unlogged_writes("test setup: 45 calendar items, the editor lists 40"):
        events = TeamEvent.objects.bulk_create(
            TeamEvent(
                tournament=tournament,
                name=f"Calendar item {i}",
                kind="ceremony",
                starts_at=dt.datetime(2030, 3, 15, 10, i, tzinfo=dt.UTC),
                ends_at=dt.datetime(2030, 3, 15, 11, i, tzinfo=dt.UTC),
            )
            for i in range(45)
        )
    hidden, listed = events[44], events[0]
    stored = [{"at": "2030-03-15T09:00:00+00:00"}]
    for event in (hidden, listed):
        ReminderRule.objects.create(
            tournament=tournament, item_key=f"event:{event.pk}", reminders=stored
        )
    host_client.post(save, {f"once_{listed.pk}": ["2030-03-15T08:30"]})
    by_key = {r.item_key: r.reminders for r in ReminderRule.objects.filter(tournament=tournament)}
    assert by_key[f"event:{hidden.pk}"] == stored
    assert by_key[f"event:{listed.pk}"] != stored
    ReminderRule.objects.filter(item_key__startswith="event:").delete()

    _set_top(tournament, "match", [30, 20], [5])
    html = host_client.get(settings).content.decode()
    assert "Team match: 30 minutes, 20 minutes before" in html, "the reset names what it replaces"
    assert "Team match: 15 minutes, 10 minutes, 5 minutes before" in html, "and the suggestions"

    # back to the defaults: a token from before a change is refused
    old = host_client.get(settings).context["reminder_reset_token"]
    _set_top(tournament, "match", [40])
    assert host_client.post(save, {"action": "defaults", "token": old}).status_code == 409
    assert _befores(_top(tournament, "match").reminders) == [40]
    current = host_client.get(settings).context["reminder_reset_token"]
    host_client.post(save, {"action": "defaults", "token": current})
    assert _befores(_top(tournament, "match").reminders) == [15, 10, 5]
    assert _befores(_top(tournament, "match").minimum) == [5]


@pytest.mark.django_db
def test_a_teams_page_names_where_its_reminders_come_from_and_saves_its_own_list(
    host_client, tournament, team
):
    # the form has the tournament's list and its minimum
    """One shared world for several facets of one scenario; a world costs more than a check."""
    _set_top(tournament, "match", [15, 10, 5], [5])
    page = _team_page(host_client, tournament, team)
    assert b"Match reminders" in page.content
    assert [r["value"] for r in page.context["reminder_rows"]] == [15, 10, 5]
    assert page.context["reminder_floor"] == ["5 minutes"]
    assert page.context["reminder_source"] == "These come from the tournament's reminders."
    assert b"Back to" not in page.content  # no own list yet: nothing to go back from
    assert b"cannot be taken off here" in page.content
    league_rule = ReminderRule.objects.create(
        tournament=tournament,
        category="match",
        league=team.league,
        reminders=reminders.as_entries([20, 5]),
    )
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == (
        f"These come from the {team.league.name} league's reminders."
    )
    assert [r["value"] for r in page.context["reminder_rows"]] == [20, 5]
    league_rule.delete()

    # a team cannot go below the minimum
    edit_token = _team_page(host_client, tournament, team).context["reminder_token"]
    own = {"own__unit": ["minutes", "minutes"]}
    host_client.post(_team_url(tournament, team), {"own__value": ["30"], "own__unit": ["minutes"]})
    assert _team_rule(team) is None

    # it saves its own list; a token from before is refused; the page says what going back replaces
    response = host_client.post(
        _team_url(tournament, team), {"own__value": ["30", "5"], **own, "token": edit_token}
    )
    assert response.status_code == 302
    assert _befores(_team_rule(team).reminders) == [30, 5]
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == "These are this team's own reminders."
    html = page.content.decode()
    assert "Back to the tournament&#x27;s" in html or "Back to the tournament's" in html
    assert "Replaces this team" in html and "30 minutes, 5 minutes before" in html
    stale = {"action": "default", "token": edit_token}
    assert host_client.post(_team_url(tournament, team), stale).status_code == 409
    assert _befores(_team_rule(team).reminders) == [30, 5]
    host_client.post(_team_url(tournament, team), {"action": "default"})
    assert _team_rule(team) is None

    # a wildcard rule covers every event category; no rule at all says so
    ReminderRule.objects.filter(tournament=tournament).delete()
    _set_top(tournament, "", [30])
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == (
        "These come from the tournament's reminders for every calendar item category."
    )
    ReminderRule.objects.filter(tournament=tournament).delete()
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == "No reminders apply to this team's matches."
