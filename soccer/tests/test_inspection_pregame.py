"""Pre-game inspections (#403): a full inspection recorded for one match, never by default."""

import datetime as dt
from urllib.parse import quote, urlencode

import pytest
from django.urls import reverse

from core.models import StaffGrant, tournament_tz
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import Inspection, InspectionPoint
from inspection.service import tournament_today
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import match_occasion, pregame_matches_today
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from soccer.tests.test_inspection_views import FULL_PASS, robot_url
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def profile(league):
    return LeagueInspectionFactory(
        league=league, category="infrared", robots_per_team=1, mode="every_game"
    )


@pytest.fixture
def team(league, profile):
    team = TeamFactory(league=league)
    RobotFactory(team=team, number=1)
    return team


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


def two_matches(stage, team):
    now = dt.datetime.now(dt.UTC)
    first = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=1))
    second = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=3))
    return first, second


def today_matches(stage, team):
    """Two matches on the tournament's local today (the page lists today's occasions only)."""
    tournament = stage.league.tournament
    day = tournament_today(tournament)
    tz = tournament_tz(tournament)
    first, second = (
        MatchFactory(
            stage=stage,
            home_team=team,
            scheduled_start=dt.datetime.combine(day, dt.time(hour), tzinfo=tz),
        )
        for hour in (10, 15)
    )
    return first, second


def form_url(team, match, **query):
    return robot_url(team, new=1, occasion=match_occasion(match), **query)


class TestPregame:
    def test_nothing_is_created_by_opening_the_page(self, inspector_client, stage, team):
        first, second = today_matches(stage, team)
        page = inspector_client.get(robot_url(team)).content.decode()
        for match in (first, second):
            assert f"&amp;occasion={quote(match_occasion(match))}" in page
            assert f"match {match.label} at " in page  # labelled by the hook
        inspector_client.get(form_url(team, first))
        assert not Inspection.objects.exists()

    def test_a_plain_save_records_no_match(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), FULL_PASS)
        inspection = Inspection.objects.get()
        assert inspection.occasion == ""
        assert match_needs(first) == ["pregame_inspection"]  # a plain inspection never counts

    def test_a_full_inspection_for_the_next_match(self, inspector_client, stage, team):
        first, second = two_matches(stage, team)
        page = inspector_client.get(form_url(team, first)).content.decode()
        assert f'name="occasion" value="{match_occasion(first)}"' in page
        resp = inspector_client.post(
            robot_url(team), {**FULL_PASS, "occasion": match_occasion(first)}
        )
        assert resp.status_code == 302 and resp["Location"] == robot_url(team, saved=1)
        inspection = Inspection.objects.get()
        assert inspection.occasion == match_occasion(first) and inspection.inspected_by is not None
        assert inspection.results.count() > 5  # the normal full checklist
        assert match_needs(first) == [] and match_needs(second) == ["pregame_inspection"]

    def test_registering_ahead_for_a_later_match_is_a_deliberate_choice(
        self, inspector_client, stage, team
    ):
        _, second = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": match_occasion(second)})
        assert Inspection.objects.get().occasion == match_occasion(second)

    def test_resaving_updates_the_same_record_and_a_plain_one_coexists(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        key = match_occasion(first)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": key})
        inspector_client.post(
            robot_url(team),
            {**FULL_PASS, "occasion": key, "result": "fail", "crit_handle": "false"},
        )
        inspector_client.post(robot_url(team), FULL_PASS)
        today = tournament_today(stage.league.tournament)
        assert Inspection.objects.filter(inspection_date=today).count() == 2
        assert Inspection.objects.get(occasion=key).result == "fail"

    def test_a_conditional_pregame_inspection_blocks_until_met(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        inspector_client.post(
            robot_url(team),
            {
                **FULL_PASS,
                "occasion": match_occasion(first),
                "result": "conditional",
                "conditions": "Tape it",
            },
        )
        assert match_needs(first) == ["conditions"]

    @pytest.mark.parametrize("case", ["third_team", "reported", "bye", "unknown"])
    def test_refused_matches(self, inspector_client, stage, team, case):
        first, _ = two_matches(stage, team)
        if case == "third_team":
            key = match_occasion(MatchFactory(stage=stage))
        elif case == "reported":
            with unlogged_writes("test data: a reported match"):
                Match.objects.filter(pk=first.pk).update(status=Match.Status.COMPLETED)
            key = match_occasion(first)
        elif case == "bye":
            key = match_occasion(
                MatchFactory(stage=stage, home_team=team, away_team=None, is_bye=True)
            )
        else:
            key = "NOPE"
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": key})
        assert resp.status_code == 400
        assert not Inspection.objects.exists()

    def test_refused_in_daily_mode(self, inspector_client, stage, team, profile):
        first, _ = today_matches(stage, team)
        point = InspectionPoint.objects.get(league=profile.league)
        point.moment = "daily"
        point.save()
        resp = inspector_client.post(
            robot_url(team), {**FULL_PASS, "occasion": match_occasion(first)}
        )
        assert resp.status_code == 400 and not Inspection.objects.exists()
        assert "occasion=" not in inspector_client.get(robot_url(team)).content.decode()

    def test_two_inspections_one_day_only_with_different_matches(self, stage, team):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        InspectionFactory(robot=robot, occasion=match_occasion(first))
        InspectionFactory(robot=robot, occasion=match_occasion(second))
        from django.db import IntegrityError, transaction

        with pytest.raises(IntegrityError), transaction.atomic():
            InspectionFactory(robot=robot, occasion=match_occasion(first))

    def test_match_page_links_to_the_pregame_form(self, scorer_client, host_client, stage, team):
        first, _ = two_matches(stage, team)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": stage.league.tournament.slug, "number": first.number},
        )
        page = host_client.get(url).content.decode()
        assert "Inspect robot 1 now" in page and f"occasion={match_occasion(first)}" in page


def test_activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match(stage, team):
    from auditlog.models import LogEntry

    first, _ = two_matches(stage, team)
    inspection = InspectionFactory(robot=team.robots.get(), occasion=match_occasion(first))
    entry = LogEntry.objects.filter(object_pk=str(inspection.pk)).first()
    assert entry.additional_data["category"] == "gameplay"
    assert entry.additional_data["involves"]["match_id"] == first.pk


def match_needs(match):
    from soccer.inspection_gate import match_clearances

    match = Match.objects.select_related("stage__league__tournament", "home_team", "away_team").get(
        pk=match.pk
    )
    clearance = match_clearances([match])[(match.pk, "home")]
    return [str(need) for need in clearance.robots[0].needs]


class TestReporting:
    def dashboard(self, client, team, **query):
        league = team.league
        url = reverse(
            "soccer:inspection_dashboard",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )
        return client.get(url + ("?" + urlencode(query) if query else "")).content.decode()

    def test_every_game_dashboard_shows_the_next_match_and_a_filter(
        self, inspector_client, stage, team
    ):
        two_matches(stage, team)
        page = self.dashboard(inspector_client, team)
        assert "Next match" in page and "before every match" in page
        # Both matches may fall on another local day; the column still renders without a match.
        assert "Can&#x27;t play next match" in page or "Can't play next match" in page

    def test_the_filter_keeps_only_teams_that_cannot_play_their_next_match(
        self, inspector_client, stage, team
    ):
        other = TeamFactory(league=stage.league, name="Other")
        RobotFactory(team=other, number=1)
        today = tournament_today(stage.league.tournament)
        noon = dt.datetime.combine(today, dt.time(12, 0), tzinfo=dt.UTC)
        match = MatchFactory(stage=stage, home_team=team, away_team=other, scheduled_start=noon)
        InspectionFactory(robot=other.robots.get(), occasion=match_occasion(match))
        everyone = self.dashboard(inspector_client, team)
        only = self.dashboard(inspector_client, team, cant_play="1")
        assert "Other" in everyone and team.name in everyone
        assert team.name in only and ">Other<" not in only
        assert "inspection needed" in only

    def test_enter_results_marker_has_a_reasons_details(self, scorer_client, stage, team):
        two_matches(stage, team)
        url = reverse("soccer:results_entry", kwargs={"slug": stage.league.tournament.slug})
        page = scorer_client.get(url).content.decode()
        assert "Inspection due: robot" in page
        assert '<details class="inspection-reasons">' in page
        assert 'class="mre-stepper' in page or "stepper" in page  # steppers stay enabled


class TestHistoryAndCorrections:
    """The robot's history lists the inspections with their match; a played match's record is
    final."""

    def play(self, match):
        with unlogged_writes("test data: a played match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)

    def test_a_plain_save_is_just_saved_and_listed_in_the_history(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        resp = inspector_client.post(robot_url(team), FULL_PASS, follow=True)
        page = resp.content.decode()
        assert "Inspection saved for the robot (Pass)." in page
        assert "does not count" not in page
        inspection = Inspection.objects.get()
        assert f"?robot=1&amp;inspection={inspection.pk}" in page  # listed in the history
        assert match_needs(first) == ["pregame_inspection"]

    def test_the_history_lists_pregame_inspections_with_their_match(
        self, inspector_client, stage, team
    ):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        for match in (first, second):
            InspectionFactory(
                robot=robot, occasion=match_occasion(match), inspection_date=yesterday
            )
        InspectionFactory(robot=robot, inspection_date=yesterday)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert f"Before match {first.label}" in page and f"Before match {second.label}" in page
        assert page.count("data-inspection=") == 3

    # clause: IN-04.ro-2
    # clause: IN-04.ro-3
    def test_nobody_edits_a_played_pregame_inspection(
        self, host_client, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspection = InspectionFactory(robot=team.robots.get(), occasion=match_occasion(first))
        self.play(first)
        for client in (host_client, inspector_client):
            resp = client.post(
                robot_url(team),
                {**FULL_PASS, "occasion": match_occasion(first), "result": "fail"},
            )
            assert resp.status_code == 400  # a played match cannot be inspected again
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def test_new_inspection_for_a_played_match_opens_no_form_without_the_match(
        self, inspector_client, stage, team
    ):
        # "New inspection" on a match record whose match was played since: the page must not
        # open the form, where saving would replace the extra inspection.
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(
            robot=robot, occasion=match_occasion(first), inspection_date=today
        )
        extra = InspectionFactory(robot=robot, inspection_date=today, notes="the extra one")
        self.play(first)
        self.play(second)
        # A record exists: it is shown, with the reason.
        resp = inspector_client.get(form_url(team, first))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert resp.context["entry"]["inspection"] == record
        assert f"Match {first.code} is not an upcoming match." in page
        # No record: the overview with the reason.
        resp = inspector_client.get(form_url(team, second))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert f"Match {second.code} is not an upcoming match." in page
        extra.refresh_from_db()
        assert extra.notes == "the extra one"

    # clause: IN-04.q39
    def test_a_played_matchs_record_offers_no_new_inspection(self, inspector_client, stage, team):
        first, _second = two_matches(stage, team)
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(
            robot=team.robots.get(), occasion=match_occasion(first), inspection_date=today
        )
        url = robot_url(team, inspection=record.pk)
        assert "new=1" in inspector_client.get(url).content.decode()
        self.play(first)
        assert "new=1" not in inspector_client.get(url).content.decode()

    def test_new_inspection_on_a_match_record_keeps_that_match(self, inspector_client, stage, team):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        InspectionFactory(robot=robot, occasion=match_occasion(first), inspection_date=today)
        record = InspectionFactory(
            robot=robot, occasion=match_occasion(second), inspection_date=today
        )
        for query in ({}, {"compare": record.pk}):
            page = inspector_client.get(
                robot_url(team, inspection=record.pk, **query)
            ).content.decode()
            assert ">New inspection</a>" in page
            assert f"&amp;occasion={quote(match_occasion(second))}" in page

    def test_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
        self, host_client, stage, team
    ):
        first, second = two_matches(stage, team)
        host_client.post(
            robot_url(team),
            {
                **FULL_PASS,
                "occasion": match_occasion(first),
                "result": "conditional",
                "conditions": "Tape it",
            },
        )
        clear = reverse(
            "inspection:robot_clear",
            kwargs={"slug": stage.league.tournament.slug, "team_pk": team.pk},
        )
        host_client.post(clear, {"robot": 1, "clear_note": "checked"})
        # Clearing does not count as the second game's pre-game inspection.
        assert match_needs(second) == ["pregame_inspection"]
        page = host_client.get(
            reverse(
                "soccer:match_edit",
                kwargs={"slug": stage.league.tournament.slug, "number": second.number},
            )
        ).content.decode()
        assert "Inspect robot 1 now" in page


def test_the_pregame_count_needs_every_fielded_robot_inspected(profile, league, stage, team):
    # Two robots fielded; one of the home robots is inspected for the match, the other is not.
    profile.robots_per_team = 2
    profile.save()
    RobotFactory(team=team, number=2)
    rival = TeamFactory(league=league)
    RobotFactory(team=rival, number=1)
    RobotFactory(team=rival, number=2)
    kickoff = dt.datetime(2026, 6, 10, 12, tzinfo=dt.UTC)
    match = MatchFactory(stage=stage, home_team=team, away_team=rival, scheduled_start=kickoff)
    day = dt.date(2026, 6, 10)
    InspectionFactory(
        robot=rival.robots.get(number=1), occasion=match_occasion(match), inspection_date=day
    )
    InspectionFactory(
        robot=rival.robots.get(number=2), occasion=match_occasion(match), inspection_date=day
    )
    InspectionFactory(
        robot=team.robots.get(number=1), occasion=match_occasion(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 1  # robot 2 of the home team is not yet
    InspectionFactory(
        robot=team.robots.get(number=2), occasion=match_occasion(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 0


class TestPlainRobotLink:
    """Q37: the robot's page in a "before each match" league lists its records; a form opens
    only through "New inspection"."""

    # clause: IN-04.q37-1
    @pytest.mark.parametrize("bound", [True, False])
    def test_a_record_today_shows_the_list_and_new_inspection_not_a_form(
        self, inspector_client, stage, team, bound
    ):
        first, _ = two_matches(stage, team)
        record = InspectionFactory(
            robot=team.robots.get(),
            occasion=match_occasion(first) if bound else "",
            inspection_date=tournament_today(stage.league.tournament),
            notes="checked at the desk",
        )
        resp = inspector_client.get(robot_url(team))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert [h["inspection"] for h in resp.context["sections"][0]["history"]] == [record]
        assert f"?robot=1&amp;inspection={record.pk}" in page
        if bound:
            assert f"Before match {first.label}" in page
        assert f'href="{robot_url(team, new=1)}">New inspection</a>' in page.replace("&amp;", "&")

    # clause: IN-04.q37-2
    def test_new_inspection_opens_the_empty_form_not_tied_to_a_match(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        InspectionFactory(
            robot=team.robots.get(),
            occasion=match_occasion(first),
            inspection_date=tournament_today(stage.league.tournament),
        )
        page = inspector_client.get(robot_url(team, new=1)).content.decode()
        assert 'id="insp-form"' in page
        assert 'name="occasion" value=""' in page
        inspector_client.post(robot_url(team), FULL_PASS)
        assert Inspection.objects.filter(occasion="").count() == 1

    # clause: IN-04.q37-3
    def test_without_a_record_today_the_page_still_opens_no_form(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        record = InspectionFactory(
            robot=team.robots.get(), occasion=match_occasion(first), inspection_date=yesterday
        )
        resp = inspector_client.get(robot_url(team))
        page = resp.content.decode()
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert [h["today"] for h in resp.context["sections"][0]["history"]] == [False]
        assert f"?robot=1&amp;inspection={record.pk}" in page

    def test_hiding_the_comparison_without_javascript_keeps_the_record(
        self, inspector_client, stage, team
    ):
        # A match record of an earlier day, compared: the no-JavaScript "Hide the comparison"
        # link goes back to the record, not to a form.
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": match_occasion(first)})
        record = Inspection.objects.get(occasion=match_occasion(first))
        record.inspection_date = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        record.save(update_fields=["inspection_date"])
        page = inspector_client.get(
            robot_url(team, inspection=record.pk, compare=record.pk)
        ).content.decode()
        hide = robot_url(team, inspection=record.pk).replace("&", "&amp;")
        assert f'href="{hide}" data-compare-toggle' in page and "Hide the comparison" in page
        resp = inspector_client.get(robot_url(team, inspection=record.pk))
        assert 'id="insp-form"' not in resp.content.decode()
        assert resp.context["entry"]["inspection"] == record
