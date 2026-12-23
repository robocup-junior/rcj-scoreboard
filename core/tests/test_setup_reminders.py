"""The Reminders step: one event category, then one place in the tree, saved one at a time (P-S13b')."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import ReminderRule
from core.notifications import reminders
from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.notification_settings_helpers import post_reminders
from tests.helpers import picked

pytestmark = pytest.mark.django_db


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _api(t):
    return reverse("tournament:setup_reminders", kwargs={"slug": t.slug})


def _get(client, t, **params):
    return client.get(_api(t), params).json()


def _rule(t, **sel):
    return ReminderRule.objects.filter(tournament=t, **sel).first()


def test_the_panel_names_the_level_and_counts_what_it_covers(host_client, started):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    from soccer.tests.factories import FieldFactory, MatchFactory, StageFactory

    league = LeagueFactory(
        tournament=started, abbrev="SE", name="Soccer Entry", league_type="soccer"
    )
    wizard.go(started, wizard.Position("remind"))
    html = host_client.get(
        reverse("tournament:notification_settings", kwargs={"slug": started.slug})
    ).content.decode()
    assert "data-reminder-step" in html and "1. Calendar item category" in html
    picker = html.split("data-rem-category>", 1)[1].split("data-rem-tree", 1)[0]
    assert picker.index("Match") < picker.index("Lunch")
    assert picked(html, "rem_category") == "match"
    assert "data-rem-tree" in html and "Everyone in the tournament" in html
    assert "Soccer Entry" in html
    assert "offsets_match__value" not in html  # the per-category fieldsets are gone

    # the live line names the level
    data = _get(host_client, started, category="match", level=f"l:teams:{league.pk}")
    assert data["line"].startswith("every Match of Soccer Entry (")
    assert data["rows"] == [15, 10, 5] and "from the tournament" in data["now"]
    assert _get(host_client, started, category="lunch", level="everyone")["rows"] == []

    # the count includes placed matches that are not published
    other = LeagueFactory(
        tournament=started, abbrev="SI", name="Soccer Infrared", league_type="soccer"
    )
    stage = StageFactory(league=other, status="open")
    field = FieldFactory(tournament=started)
    start = timezone.now() + dt.timedelta(hours=3)
    matches = [
        MatchFactory(stage=stage, scheduled_start=start, field=field, visibility="internal")
        for _ in range(3)
    ]
    MatchFactory(stage=stage, scheduled_start=None, visibility="internal")  # not placed
    # A placed match with no team yet (a knockout slot): no team gets a notice for it, before
    # Publish or after, so it does not count.
    MatchFactory(
        stage=stage,
        scheduled_start=start,
        field=field,
        visibility="internal",
        home_team=None,
        away_team=None,
    )
    data = _get(host_client, started, category="match", level=f"l:teams:{other.pk}")
    assert data["line"] == "every Match of Soccer Infrared (3)"
    assert data["count"] == 3
    # A team's own level counts the match too, for the home team and the away team alike.
    for team in (matches[0].home_team, matches[0].away_team):
        assert _get(host_client, started, category="match", level=f"t:{team.pk}")["count"] == 1


def test_each_level_saves_on_its_own_and_a_stale_or_bad_save_writes_nothing(host_client, started):
    # bad input is refused with nothing written
    """One shared world for several facets of one scenario; a world costs more than a check."""
    before = ReminderRule.objects.count()
    token = _get(host_client, started, category="match", level="everyone")["token"]
    for body in (
        {"category": "nope", "level": "everyone", "rows": [{"before": 5}]},
        {"category": "match", "level": "t:99999", "rows": [{"before": 5}]},
        {"category": "match", "level": "everyone", "rows": [{"before": 0}]},
        {"category": "match", "level": "everyone", "verb": "replace", "rows": []},
    ):
        response = post_reminders(host_client, started, **body, token=token)
        assert response.status_code == 400, body
    assert ReminderRule.objects.count() == before

    # the team level writes a team rule that wins and matches the team page
    league = LeagueFactory(tournament=started, abbrev="SO", league_type="soccer")
    team = TeamFactory(league=league, name="RoboRats")
    body = post_reminders(
        host_client,
        started,
        category="match",
        level=f"t:{team.pk}",
        verb="replace",
        rows=[{"before": 45}],
    ).json()
    assert body["ok"] and "RoboRats" in body["line"]
    rule = _rule(started, category="match", team=team)
    assert rule.league_id is None and rule.discipline == ""  # as the team page stores it
    rules = reminders.load_rules(started)
    target = reminders.Target("match", "soccer", league.pk, team.pk, "")
    # Its own list, plus the tournament's floor (5 minutes for a team) that it may not drop.
    assert reminders.effective_with_source(rules, target).befores == [45, 5]
    other = TeamFactory(league=league)
    assert reminders.effective_with_source(
        rules, reminders.Target("match", "soccer", league.pk, other.pk, "")
    ).befores == [15, 10, 5]
    assert 5 in reminders.minimum_above(rules, target)

    # saving a league writes one league rule and says what it did; the tournament's is untouched
    entry = LeagueFactory(
        tournament=started, abbrev="SE", name="Soccer Entry", league_type="soccer"
    )
    response = post_reminders(
        host_client,
        started,
        category="match",
        level=f"l:teams:{entry.pk}",
        verb="replace",
        rows=[{"before": 20}, {"before": 5}],
    )
    body = response.json()
    assert response.status_code == 200 and body["ok"]
    rule = _rule(started, category="match", league=entry, team=None)
    assert [e["before"] for e in rule.reminders] == [20, 5]
    assert "20 minutes" in body["message"] or "20 min" in body["message"]
    assert any("Soccer Entry" in b for b in body["bullets"])
    assert [
        e["before"]
        for e in _rule(started, category="match", league=None, team=None, discipline="").reminders
    ] == [15, 10, 5]

    # add and remove verbs; the preview writes nothing
    level = f"l:teams:{league.pk}"
    preview = post_reminders(
        host_client,
        started,
        category="match",
        level=level,
        verb="add",
        rows=[{"before": 2}],
        preview=True,
    )
    assert preview.json()["bullets"] and not _rule(started, category="match", league=league)
    post_reminders(
        host_client, started, category="match", level=level, verb="add", rows=[{"before": 2}]
    )
    assert [e["before"] for e in _rule(started, category="match", league=league).reminders] == [
        15,
        10,
        5,
        2,
    ]
    post_reminders(host_client, started, category="match", level=level, verb="remove", rows=[])
    assert _rule(started, category="match", league=league).reminders == []

    # a discipline and the tournament save on their own
    post_reminders(
        host_client,
        started,
        category="match",
        level="d:soccer",
        verb="replace",
        rows=[{"before": 30}],
    )
    assert [
        e["before"] for e in _rule(started, category="match", discipline="soccer").reminders
    ] == [30]
    post_reminders(
        host_client,
        started,
        category="lunch",
        level="everyone",
        verb="replace",
        rows=[{"before": 10}],
    )
    assert [
        e["before"]
        for e in _rule(started, category="lunch", discipline="", league=None, team=None).reminders
    ] == [10]

    # an old tab without a reminder token cannot replace the current rows
    top = _rule(started, category="match", league=None, team=None, discipline="", item_key="")
    top.reminders = reminders.as_entries([23])
    top.save()
    payload = {"category": "match", "level": "everyone", "verb": "replace", "rows": [{"before": 7}]}
    response = host_client.post(_api(started), payload, content_type="application/json")
    assert response.status_code == 409 and response.json()["stale"]
    top.refresh_from_db()
    assert [entry["before"] for entry in top.reminders] == [23]

    # a level saved by someone else meanwhile refuses the older rows
    level = {"category": "match", "level": "everyone"}
    mine = _get(host_client, started, **level)["token"]
    theirs = post_reminders(host_client, started, **level, verb="replace", rows=[{"before": 30}])
    assert theirs.json()["ok"]
    response = post_reminders(
        host_client, started, **level, verb="replace", rows=[{"before": 7}], token=mine
    )
    assert response.status_code == 409
    assert response.json()["stale"] is True
    top.refresh_from_db()
    assert [e["before"] for e in top.reminders] == [30]
    again = post_reminders(
        host_client,
        started,
        **level,
        verb="replace",
        rows=[{"before": 7}],
        token=theirs.json()["token"],
    )
    assert again.json()["ok"]

    # back to the suggested reminders calls restore_suggested
    response = host_client.post(
        reverse("tournament:notification_reminders", kwargs={"slug": started.slug}),
        {"action": "defaults"},
    )
    assert response.status_code == 302
    top.refresh_from_db()
    assert [e["before"] for e in top.reminders] == [15, 10, 5]
