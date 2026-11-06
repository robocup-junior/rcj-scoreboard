"""Reminder rules: which rule wins for an item, and what the minimum adds (P-N3)."""

import itertools

import pytest
from django.http import QueryDict

from core import reminders
from core.models import ReminderRule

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


@pytest.mark.parametrize(
    ("higher", "lower"),
    list(itertools.combinations(list(LEVEL_SELECTORS), 2)),
    ids=lambda v: v,
)
def test_the_more_specific_level_wins(higher, lower):
    rules = [
        rule([1], **LEVEL_SELECTORS[lower]),
        rule([2], **LEVEL_SELECTORS[higher]),
    ]
    assert befores(reminders.resolve(rules, ITEM)) == [2]
    assert befores(reminders.resolve(rules[::-1], ITEM)) == [2]  # not the order they come in


def test_a_set_category_beats_the_wildcard_at_the_same_level():
    rules = [rule([30], category=""), rule([10], category="match")]
    assert befores(reminders.resolve(rules, ITEM)) == [10]


def test_a_more_specific_wildcard_beats_a_less_specific_set_category():
    # "this team: everything 30 minutes before" beats "the league's matches: 10 minutes".
    rules = [rule([10], league_id=5), rule([30], category="", team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [30]


def test_no_rule_means_no_reminder():
    assert reminders.resolve([], ITEM) == []
    other_league = rule([10], league_id=99)
    other_category = rule([10], category="lunch")
    other_item = rule([10], item_key="soccer.match:13")
    assert reminders.resolve([other_league, other_category, other_item], ITEM) == []


def test_a_rule_for_a_deleted_item_is_ignored():
    stale = rule([99], item_key="soccer.match:404")
    assert befores(reminders.resolve([rule([15]), stale], ITEM)) == [15]


def test_the_minimum_of_a_rule_above_is_always_added():
    rules = [rule([15], [5]), rule([60], team_id=7)]
    found = reminders.effective_with_source(rules, ITEM)
    assert befores(found.reminders) == [60, 5]
    assert found.minimum == [5]
    assert found.level == "team"


def test_the_winners_own_minimum_is_added_too():
    assert befores(reminders.resolve([rule([15], [5, 3])], ITEM)) == [15, 5, 3]


def test_a_minimum_of_a_rule_that_does_not_match_is_ignored():
    rules = [rule([15], [5], league_id=99), rule([60], team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [60]


def test_an_empty_team_rule_still_gets_the_minimum():
    rules = [rule([15], [5]), rule([], team_id=7)]
    assert befores(reminders.resolve(rules, ITEM)) == [5]


def test_fixed_times_are_kept_and_never_the_minimum_of_a_lower_level():
    at = "2030-03-14T18:00:00+00:00"
    winner = rule([], item_key="soccer.match:12")
    winner.reminders = [{"at": at}]
    found = reminders.resolve([rule([15], [5]), winner], ITEM)
    assert found == [{"before": 5}, {"at": at}]


def test_points_are_stable_keys_before_the_start():
    import datetime as dt

    start = dt.datetime(2030, 3, 14, 14, 0, tzinfo=dt.UTC)
    at = dt.datetime(2030, 3, 14, 9, 0, tzinfo=dt.UTC)
    entries = reminders.as_entries([15, 5], [at, start + dt.timedelta(hours=1)])
    got = dict(reminders.points(entries, start))
    assert got["m15"] == start - dt.timedelta(minutes=15)
    assert got["m5"] == start - dt.timedelta(minutes=5)
    assert got[f"a{int(at.timestamp())}"] == at
    assert len(got) == 3  # a fixed time after the start is dropped


def test_a_lower_rule_may_not_drop_the_minimum():
    rules = [rule([15], [5])]
    below_team = (0, 1, 0, 0, 1)
    assert reminders.check_lower_level(rules, ITEM, [60, 5], below_team) == [60, 5]
    with pytest.raises(reminders.ReminderError):
        reminders.check_lower_level(rules, ITEM, [60], below_team)


def test_specificity_and_level():
    assert reminders.specificity(rule([1])) == (0, 0, 0, 0, 1)
    assert reminders.specificity(rule([1], category="", team_id=7)) == (0, 1, 0, 0, 0)
    assert [reminders.level(rule([1], **s)) for s in LEVEL_SELECTORS.values()] == list(
        LEVEL_SELECTORS
    )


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
from tests.helpers import assert_access  # noqa: E402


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


@pytest.mark.django_db
def test_the_host_saves_several_reminders_and_a_minimum(host_client, tournament):
    response = host_client.post(
        _url("notification_reminders", tournament),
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
    conf = NotificationSettings.objects.get(tournament=tournament)
    assert not conf.enabled  # saving reminders never switches notifications on


@pytest.mark.django_db
def test_a_bad_row_saves_nothing(host_client, tournament):
    NotificationSettings.objects.create(tournament=tournament)
    _set_top(tournament, "match", [15])
    host_client.post(
        _url("notification_reminders", tournament),
        {"offsets_match__value": ["soon"], "offsets_match__unit": ["minutes"]},
    )
    assert _befores(_top(tournament, "match").reminders) == [15]


@pytest.mark.django_db
def test_back_to_the_defaults(host_client, tournament):
    NotificationSettings.objects.create(tournament=tournament)
    _set_top(tournament, "match", [40])
    host_client.post(_url("notification_reminders", tournament), {"action": "defaults"})
    assert _befores(_top(tournament, "match").reminders) == [15, 10, 5]
    assert _befores(_top(tournament, "match").minimum) == [5]


@pytest.mark.django_db
def test_the_reset_button_names_the_saved_reminders_and_the_suggested_ones(host_client, tournament):
    NotificationSettings.objects.create(tournament=tournament)
    _set_top(tournament, "match", [30, 20], [5])
    _set_top(tournament, "shift", [60])
    _set_top(tournament, "briefing", [])
    ReminderRule.objects.create(
        tournament=tournament, item_key="event:7", reminders=[{"at": "2026-05-01T10:00:00+00:00"}]
    )
    html = host_client.get(_url("notification_settings", tournament)).content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "Team match: 30 minutes, 20 minutes before" in html
    assert "Referee briefing: none before" in html
    assert "least a team may be sent: Team match 5 minutes" in html
    assert "1 fixed time for one-off events" in html
    # With: the suggestions (the seed).
    assert "Team match: 15 minutes, 10 minutes, 5 minutes before" in html
    assert "Referee briefing: 1 day, 6 hours, 15 minutes before" in html


@pytest.mark.django_db
def test_the_reset_button_says_so_when_nothing_is_saved_yet(host_client, tournament):
    html = host_client.get(_url("notification_settings", tournament)).content.decode()
    assert "nothing is saved yet, so only what you have typed" in html


@pytest.mark.django_db
def test_only_a_host_saves_reminders(client_for, tournament):
    assert_access(
        client_for,
        _url("notification_reminders", tournament),
        method="post",
        anon=404,
        viewer=403,
        scorer=403,
    )


@pytest.mark.django_db
def test_the_settings_page_shows_the_suggested_reminders_until_saved(host_client, tournament):
    response = host_client.get(_url("notification_settings", tournament))
    html = response.content.decode()
    assert "Referee briefing" in html and "Team match" in html and "Referee shift" in html
    assert "Nothing is saved yet" in html
    blocks = {b["kind"]: b["offsets"] for b in response.context["reminder_blocks"]}
    assert [r["value"] for r in blocks["match"]] == [15, 10, 5]
    assert [(r["value"], r["unit"]) for r in blocks["briefing"]] == [
        (1, "days"),
        (6, "hours"),
        (15, "minutes"),
    ]
    assert [(r["value"], r["unit"]) for r in blocks["shift"]] == [(12, "minutes")]
    assert not NotificationSettings.objects.filter(tournament=tournament).exists()


@pytest.mark.django_db
def test_one_off_events_are_listed_for_fixed_times(host_client, tournament):
    from core.models import TeamEvent

    TeamEvent.objects.create(
        tournament=tournament,
        name="Closing ceremony",
        kind="ceremony",
        starts_at=dt.datetime(2030, 3, 15, 16, tzinfo=dt.UTC),
        ends_at=dt.datetime(2030, 3, 15, 16, 30, tzinfo=dt.UTC),
    )
    response = host_client.get(_url("notification_settings", tournament))
    assert [e["event"].name for e in response.context["reminder_events"]] == ["Closing ceremony"]


def _team_url(tournament, team):
    return _url("team_reminders", tournament, abbrev=team.league.abbrev, pk=team.pk)


def _team_rule(team):
    return ReminderRule.objects.filter(team=team, category="match").first()


@pytest.mark.django_db
def test_a_team_page_saves_the_teams_own_list(host_client, tournament, team):
    response = host_client.post(
        _team_url(tournament, team),
        {"own__value": ["30", "2"], "own__unit": ["minutes", "minutes"]},
    )
    assert response.status_code == 302
    assert _befores(_team_rule(team).reminders) == [30, 2]
    host_client.post(_team_url(tournament, team), {"action": "default"})
    assert _team_rule(team) is None


@pytest.mark.django_db
def test_a_team_cannot_go_below_the_minimum(host_client, tournament, team):
    _set_top(tournament, "match", [15], [5])
    host_client.post(_team_url(tournament, team), {"own__value": ["30"], "own__unit": ["minutes"]})
    assert _team_rule(team) is None
    host_client.post(
        _team_url(tournament, team),
        {"own__value": ["30", "5"], "own__unit": ["minutes", "minutes"]},
    )
    assert _befores(_team_rule(team).reminders) == [30, 5]


@pytest.mark.django_db
def test_the_team_page_has_the_form_with_the_tournaments_list(host_client, tournament, team):
    _set_top(tournament, "match", [15, 10, 5], [5])
    response = host_client.get(_url("team_edit", tournament, abbrev=team.league.abbrev, pk=team.pk))
    assert b"Match reminders" in response.content
    assert [r["value"] for r in response.context["reminder_rows"]] == [15, 10, 5]
    assert response.context["reminder_floor"] == ["5 minutes"]


@pytest.mark.django_db
def test_the_plan_from_post_is_what_the_planner_reads(host_client, tournament):
    post = QueryDict("offsets_shift__value=12&offsets_shift__unit=minutes")
    assert plan_from_post(post, tournament)["offsets"]["shift"] == [12]
    host_client.post(
        _url("notification_reminders", tournament),
        {"offsets_shift__value": ["12"], "offsets_shift__unit": ["minutes"]},
    )
    rules = reminders.load_rules(tournament)
    found = reminders.resolve(rules, reminders.Target(category="shift", item_key="shift:1"))
    assert found == [{"before": 12}]


@pytest.mark.django_db
def test_saving_keeps_one_off_times_of_events_the_editor_did_not_list(host_client, tournament):
    # V5-3: the editor lists 40 events; the 41st and later keep their stored times.
    from core.models import TeamEvent

    events = [
        TeamEvent.objects.create(
            tournament=tournament,
            name=f"Event {i}",
            kind="ceremony",
            starts_at=dt.datetime(2030, 3, 15, 10, i, tzinfo=dt.UTC),
            ends_at=dt.datetime(2030, 3, 15, 11, i, tzinfo=dt.UTC),
        )
        for i in range(45)
    ]
    hidden, listed = events[44], events[0]
    stored = [{"at": "2030-03-15T09:00:00+00:00"}]
    for event in (hidden, listed):
        ReminderRule.objects.create(
            tournament=tournament, item_key=f"event:{event.pk}", reminders=stored
        )
    host_client.post(
        _url("notification_reminders", tournament),
        {f"once_{listed.pk}": ["2030-03-15T08:30"]},
    )
    by_key = {r.item_key: r.reminders for r in ReminderRule.objects.filter(tournament=tournament)}
    assert by_key[f"event:{hidden.pk}"] == stored
    assert by_key[f"event:{listed.pk}"] != stored


def _team_page(host_client, tournament, team):
    return host_client.get(_url("team_edit", tournament, abbrev=team.league.abbrev, pk=team.pk))


@pytest.mark.django_db
def test_the_team_page_names_the_level_the_reminders_come_from(host_client, tournament, team):
    _set_top(tournament, "match", [15, 10, 5], [5])
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == "These come from the tournament's reminders."
    assert b"Back to" not in page.content  # no own list yet: nothing to go back from
    assert b"cannot be taken off here" in page.content
    ReminderRule.objects.create(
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


@pytest.mark.django_db
def test_the_wildcard_source_says_it_covers_every_event_category(host_client, tournament, team):
    ReminderRule.objects.filter(tournament=tournament).delete()
    _set_top(tournament, "", [30])
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == (
        "These come from the tournament's reminders for every event category."
    )


@pytest.mark.django_db
def test_back_to_the_tournaments_says_what_it_replaces_and_with_what(host_client, tournament, team):
    _set_top(tournament, "match", [15, 10, 5], [5])
    host_client.post(
        _team_url(tournament, team),
        {"own__value": ["30", "5"], "own__unit": ["minutes", "minutes"]},
    )
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == "These are this team's own reminders."
    html = page.content.decode()
    assert "Back to the tournament&#x27;s" in html or "Back to the tournament's" in html
    assert "Replaces this team" in html and "30 minutes, 5 minutes before" in html
    assert "15 minutes, 10 minutes, 5 minutes before" in html


@pytest.mark.django_db
def test_no_rule_at_all_says_so(host_client, tournament, team):
    ReminderRule.objects.filter(tournament=tournament).delete()
    page = _team_page(host_client, tournament, team)
    assert page.context["reminder_source"] == "No reminders apply to this team's matches."
