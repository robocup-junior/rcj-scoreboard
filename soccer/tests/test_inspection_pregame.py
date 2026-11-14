"""Pre-game inspections (#403): a full inspection recorded for one match, never by default."""

import datetime as dt
from urllib.parse import quote, urlencode

import pytest
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import Inspection, InspectionPoint
from inspection.service import tournament_today
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import match_occasion, pregame_matches_today
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from soccer.tests.test_inspection_views import FULL_PASS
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


def robot_url(team, **query):
    league = team.league
    url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    return url + ("?" + urlencode(query) if query else "")


class TestPregame:
    def test_nothing_is_created_by_opening_the_page(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert "Inspection before a match" in page and f"Match {first.code}" in page
        inspector_client.get(robot_url(team, match=first.code))
        assert not Inspection.objects.exists()

    def test_a_plain_save_records_no_match(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), FULL_PASS)
        inspection = Inspection.objects.get()
        assert inspection.occasion == ""
        assert match_needs(first) == ["pregame_inspection"]  # a plain inspection never counts

    def test_a_full_inspection_for_the_next_match(self, inspector_client, stage, team):
        first, second = two_matches(stage, team)
        page = inspector_client.get(robot_url(team, match=first.code)).content.decode()
        assert f'name="match" value="{first.code}"' in page
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "match": first.code})
        assert resp.status_code == 302 and f"match={quote(first.code, safe='')}" in resp["Location"]
        inspection = Inspection.objects.get()
        assert inspection.occasion == match_occasion(first) and inspection.inspected_by is not None
        assert inspection.results.count() > 5  # the normal full checklist
        assert match_needs(first) == [] and match_needs(second) == ["pregame_inspection"]

    def test_registering_ahead_for_a_later_match_is_a_deliberate_choice(
        self, inspector_client, stage, team
    ):
        _, second = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "match": second.code})
        assert Inspection.objects.get().occasion == match_occasion(second)

    def test_resaving_updates_the_same_record_and_a_plain_one_coexists(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "match": first.code})
        inspector_client.post(
            robot_url(team),
            {**FULL_PASS, "match": first.code, "result": "fail", "crit_handle": "false"},
        )
        inspector_client.post(robot_url(team), FULL_PASS)
        today = tournament_today(stage.league.tournament)
        assert Inspection.objects.filter(inspection_date=today).count() == 2
        assert Inspection.objects.get(occasion=match_occasion(first)).result == "fail"

    def test_a_conditional_pregame_inspection_blocks_until_met(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        inspector_client.post(
            robot_url(team),
            {**FULL_PASS, "match": first.code, "result": "conditional", "conditions": "Tape it"},
        )
        assert match_needs(first) == ["conditions"]

    @pytest.mark.parametrize("case", ["third_team", "reported", "bye", "unknown"])
    def test_refused_matches(self, inspector_client, stage, team, case):
        first, _ = two_matches(stage, team)
        if case == "third_team":
            code = MatchFactory(stage=stage).code
        elif case == "reported":
            with unlogged_writes("test data: a reported match"):
                Match.objects.filter(pk=first.pk).update(status=Match.Status.COMPLETED)
            code = first.code
        elif case == "bye":
            code = MatchFactory(stage=stage, home_team=team, away_team=None, is_bye=True).code
        else:
            code = "NOPE"
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "match": code})
        assert resp.status_code == 400
        assert not Inspection.objects.exists()

    def test_refused_in_daily_mode(self, inspector_client, stage, team, profile):
        first, _ = two_matches(stage, team)
        point = InspectionPoint.objects.get(league=profile.league)
        point.moment = "daily"
        point.save()
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "match": first.code})
        assert resp.status_code == 400 and not Inspection.objects.exists()
        assert (
            "Inspection before a match"
            not in inspector_client.get(robot_url(team)).content.decode()
        )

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
        assert "Inspect robot 1 now" in page and f"?match={quote(first.code)}" in page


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
    """The day's inspections are listed with their match; the committee can correct them."""

    def play(self, match):
        with unlogged_writes("test data: a played match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)

    def delete_url(self, team):
        """The committee's delete route no longer exists."""
        return robot_url(team).split("?")[0] + "inspection/delete/"

    def test_a_plain_save_is_just_saved_and_listed_as_an_extra_inspection(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        resp = inspector_client.post(robot_url(team), FULL_PASS, follow=True)
        page = resp.content.decode()
        assert "Checklist saved for robot 1 (Pass)." in page
        assert "does not count" not in page
        assert "Extra inspection" in page  # listed on the day
        assert match_needs(first) == ["pregame_inspection"]

    def test_the_read_only_day_lists_pregame_inspections_with_their_match(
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
        page = inspector_client.get(robot_url(team, date=yesterday.isoformat())).content.decode()
        assert f"Before match {first.code}" in page and f"Before match {second.code}" in page
        assert "Extra inspection" in page

    # clause: IN-04.ro-2
    # clause: IN-04.ro-3
    def test_nobody_edits_or_deletes_a_played_pregame_inspection(
        self, host_client, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspection = InspectionFactory(robot=team.robots.get(), occasion=match_occasion(first))
        self.play(first)
        for client in (host_client, inspector_client):
            resp = client.post(
                robot_url(team), {**FULL_PASS, "match": first.code, "result": "fail"}
            )
            assert resp.status_code == 400  # a played match cannot be inspected again
            resp = client.post(
                self.delete_url(team),
                {"date": inspection.inspection_date.isoformat(), "inspection": inspection.pk},
            )
            assert resp.status_code == 404
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def test_new_inspection_for_a_played_match_opens_no_form_without_the_match(
        self, inspector_client, stage, team
    ):
        # "New inspection" on a match record whose match was played since: the page must not
        # open the form without the match, where saving would replace the extra inspection.
        first, _ = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(
            robot=robot, occasion=match_occasion(first), inspection_date=today
        )
        extra = InspectionFactory(robot=robot, inspection_date=today, notes="the extra one")
        self.play(first)
        for query in ({"match": first.code}, {"new": 1, "match": first.code}):
            resp = inspector_client.get(robot_url(team, **query))
            page = resp.content.decode()
            assert resp.status_code == 200
            assert 'id="checklist-form"' not in page and 'name="result"' not in page
            assert record in [e["inspection"] for e in resp.context["entries"]]
        assert f"Match {first.code} is not an upcoming match." in page  # only for ?new=1
        extra.refresh_from_db()
        assert extra.notes == "the extra one"

    # clause: IN-04.q39
    def test_new_inspection_button_is_absent_on_a_played_matchs_record(
        self, inspector_client, stage, team
    ):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(
            robot=robot, occasion=match_occasion(first), inspection_date=today
        )
        InspectionFactory(robot=robot, occasion=match_occasion(second), inspection_date=today)
        button = ">New inspection</a>"
        views = lambda m, r: (  # noqa: E731
            {"match": m.code},
            {"date": today.isoformat(), "compare": r.pk},
        )
        record2 = robot.inspections.get(occasion=match_occasion(second))
        for query in views(second, record2):
            assert button in inspector_client.get(robot_url(team, **query)).content.decode()
        self.play(first)
        for query in views(first, record):
            page = inspector_client.get(robot_url(team, **query)).content.decode()
            assert button not in page and "Record today" in page

    def test_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
        self, host_client, stage, team
    ):
        first, second = two_matches(stage, team)
        host_client.post(
            robot_url(team),
            {**FULL_PASS, "match": first.code, "result": "conditional", "conditions": "Tape it"},
        )
        clear = reverse(
            "soccer:robot_inspection_clear",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "team_pk": team.pk,
                "number": 1,
            },
        )
        host_client.post(clear, {"clear_note": "checked"})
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
    """Q37: the robot's link without a match, in a "before each match" league."""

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
        assert 'id="checklist-form"' not in page and 'name="result"' not in page
        assert [e["inspection"] for e in resp.context["entries"]] == [record]
        label = f"Before match {first.code}" if bound else "Extra inspection"
        assert label in page and "checked at the desk" in page and "· recorded" in page
        assert f'{robot_url(team)}?new=1">New inspection</a>' in page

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
        assert 'id="checklist-form"' in page
        assert 'type="hidden" name="match"' not in page
        inspector_client.post(robot_url(team), FULL_PASS)
        assert Inspection.objects.filter(occasion="").count() == 1

    # clause: IN-04.q37-3
    def test_without_a_record_today_the_page_opens_the_empty_form(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        InspectionFactory(
            robot=team.robots.get(), occasion=match_occasion(first), inspection_date=yesterday
        )
        page = inspector_client.get(robot_url(team)).content.decode()
        assert 'id="checklist-form"' in page and "· recorded" not in page

    # clause: IN-04.q37-4
    @pytest.mark.parametrize("moment", ["daily", "once"])
    def test_other_modes_keep_the_form_beside_a_match_record(
        self, inspector_client, stage, team, profile, moment
    ):
        first, _ = two_matches(stage, team)
        point = InspectionPoint.objects.get(league=profile.league)
        point.moment = moment
        point.save()
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        InspectionFactory(robot=robot, occasion=match_occasion(first), inspection_date=today)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert 'id="checklist-form"' in page  # only a record without a match is shown instead
        InspectionFactory(robot=robot, inspection_date=today)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert 'id="checklist-form"' not in page and "· recorded" in page

    def test_hiding_the_comparison_without_javascript_keeps_the_match_record(
        self, inspector_client, stage, team
    ):
        # A match record of an earlier day, compared on today's page: the no-JavaScript
        # "Hide the comparison" link keeps the match, so it shows the record, not a form.
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "match": first.code})
        record = Inspection.objects.get(occasion=match_occasion(first))
        today = tournament_today(stage.league.tournament)
        record.inspection_date = today - dt.timedelta(days=1)
        record.save(update_fields=["inspection_date"])
        page = inspector_client.get(
            robot_url(team, date=today.isoformat(), compare=record.pk)
        ).content.decode()
        hide = f"?date={today.isoformat()}&amp;match={quote(first.code)}"
        assert f'href="{hide}" data-compare-toggle' in page
        resp = inspector_client.get(robot_url(team) + hide.replace("&amp;", "&"))
        assert 'id="checklist-form"' not in resp.content.decode()
        assert [e["inspection"] for e in resp.context["entries"]] == [record]
