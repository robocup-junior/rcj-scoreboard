"""The dashboard setup checklist: step state, visibility and the hide / show toggle."""

import datetime

import pytest
from django.urls import reverse

from core.setup_checklist import checklist, is_complete
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _steps(tournament):
    return {step.key: step for step in checklist(tournament)}


def test_new_tournament_has_nothing_done_and_blocked_league_steps(tournament):
    steps = _steps(tournament)
    assert list(steps) == ["leagues", "time_window", "fields", "referees", "teams", "stages"]
    assert not any(step.done for step in steps.values())
    assert steps["fields"].url is None
    assert steps["stages"].url is None
    assert steps["fields"].blocked_by == steps["stages"].blocked_by == "Add a league first."
    assert steps["leagues"].blocked_by == ""
    assert not steps["referees"].required
    assert not steps["time_window"].required
    assert not is_complete(list(steps.values()))


def test_counts_and_links_follow_the_first_league(tournament):
    first = LeagueFactory(tournament=tournament, abbrev="AAA", order=1)
    LeagueFactory(tournament=tournament, abbrev="BBB", order=2)
    FieldFactory(tournament=tournament)
    TeamFactory.create_batch(3, league=first)
    steps = _steps(tournament)
    assert (steps["leagues"].count, steps["fields"].count, steps["teams"].count) == (2, 1, 3)
    assert steps["fields"].url == reverse(
        "tournament:field_list", kwargs={"slug": tournament.slug, "abbrev": "AAA"}
    )


def test_required_steps_alone_complete_it(tournament, league):
    FieldFactory(tournament=tournament)
    TeamFactory(league=league)
    StageFactory(league=league)
    steps = checklist(tournament)
    assert not _steps(tournament)["referees"].done
    assert is_complete(steps)


def test_time_window_step_shows_the_window(tournament):
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    step = _steps(tournament)["time_window"]
    assert step.done
    assert step.display == "09:00-17:00"
    assert step.url == reverse("tournament:edit", kwargs={"slug": tournament.slug})


def test_time_window_step_reads_not_set_until_a_window_is_set(tournament):
    step = _steps(tournament)["time_window"]
    assert not step.done
    assert step.display == "not set"


def test_time_window_step_is_done_when_every_league_has_its_own_hours(tournament):
    first = LeagueFactory(tournament=tournament, abbrev="AAA")
    second = LeagueFactory(tournament=tournament, abbrev="BBB")
    for league in (first, second):
        league.day_starts_at, league.day_ends_at = datetime.time(9), datetime.time(17)
    first.save()
    assert _steps(tournament)["time_window"].display == "not set"  # BBB has none

    second.save()
    step = _steps(tournament)["time_window"]
    assert step.done
    assert step.display == "per league"


def test_referees_are_counted(tournament):
    RefereeFactory(tournament=tournament)
    assert _steps(tournament)["referees"].done


class TestDashboard:
    def _url(self, tournament):
        return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})

    @pytest.mark.parametrize(("role", "shown"), [("host", True), ("scorer", False)])
    def test_only_hosts_see_it(self, client_for, tournament, role, shown):
        body = client_for(role).get(self._url(tournament)).content
        assert (b"Get set up" in body) is shown

    def test_time_window_step_shows_the_hours(self, host_client, tournament):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save()
        body = host_client.get(self._url(tournament)).content.decode()
        assert '<span class="setup-step-count mono">09:00-17:00</span>' in body

    def test_optional_steps_no_longer_say_optional_and_explain_themselves(
        self, host_client, tournament
    ):
        body = host_client.get(self._url(tournament)).content.decode()
        assert "optional</span>" not in body
        assert "The hours play runs each day" in body
        assert "The people who referee matches" in body
        assert ">Calendar</a>" in body  # the Events button is the Calendar one since W-8

    def test_stages_step_opens_the_stages_panel(self, tournament):
        LeagueFactory(tournament=tournament, abbrev="AAA", order=1)
        league_page = reverse(
            "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": "AAA"}
        )
        assert _steps(tournament)["stages"].url == f"{league_page}#stages-panel"

    def test_blocked_steps_say_what_unlocks_them(self, client_for, tournament):
        body = client_for("host").get(self._url(tournament)).content.decode()
        assert body.count("Add a league first.") == 2

    def test_unblocked_steps_drop_the_hint(self, client_for, tournament, league):
        body = client_for("host").get(self._url(tournament)).content.decode()
        assert "Add a league first." not in body

    def test_hidden_once_complete(self, client_for, tournament, league):
        FieldFactory(tournament=tournament)
        TeamFactory(league=league)
        StageFactory(league=league)
        body = client_for("host").get(self._url(tournament)).content
        assert b"Get set up" not in body
        assert b"Setup checklist" not in body

    def test_hide_then_show_again(self, client_for, tournament):
        client = client_for("host")
        toggle = reverse("tournament:setup_checklist_toggle", kwargs={"slug": tournament.slug})
        client.post(toggle, {"hidden": "1"})
        tournament.refresh_from_db()
        assert tournament.setup_checklist_hidden
        body = client.get(self._url(tournament)).content
        assert b"Get set up" not in body
        assert b"Show the setup checklist" in body
        client.post(toggle)
        tournament.refresh_from_db()
        assert not tournament.setup_checklist_hidden

    def test_toggle_is_host_only_and_post_only(self, client_for, tournament):
        toggle = reverse("tournament:setup_checklist_toggle", kwargs={"slug": tournament.slug})
        assert_access(client_for, toggle, method="post", anon=404, viewer=403, scorer=403, host=302)
        assert client_for("host").get(toggle).status_code == 405
