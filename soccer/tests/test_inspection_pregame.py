"""Pre-game inspections (#403): a full inspection recorded for one match, never by default."""

import datetime as dt
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils.html import escape

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from inspection.models import Inspection, InspectionPoint
from inspection.service import tournament_today
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    robot_url,
)
from soccer.inspection_gate import KIND, pregame_matches_today
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet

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


def two_matches(stage, team):
    now = dt.datetime.now(dt.UTC)
    first = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=1))
    second = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=3))
    return first, second


def add_daily_point(league):
    """A second, every-day point: a plain inspection (one without a match) is recorded at it."""
    before_each = InspectionPoint.objects.get(league=league, moment="before_each")
    InspectionPoint.objects.create(
        league=league, name="Each morning", moment="daily", checklist=before_each.checklist
    )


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
    return robot_url(team, new=1, occasion=KIND.key(match), **query)


class TestPregame:
    def facet_nothing_is_created_by_opening_the_page(self, inspector_client, stage, team):
        first, second = today_matches(stage, team)
        page = inspector_client.get(robot_url(team)).content.decode()
        for match in (first, second):
            assert f"&amp;occasion={quote(KIND.key(match))}" in page
            assert f"match {match.label} at " in page  # labelled by the hook
        inspector_client.get(form_url(team, first))
        assert not Inspection.objects.exists()

    def facet_a_plain_save_records_no_match(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        add_daily_point(stage.league)
        inspector_client.post(robot_url(team), FULL_PASS)
        inspection = Inspection.objects.get()
        assert inspection.occasion == ""
        # a plain inspection never counts for the match (the daily point may still ask its own)
        assert "pregame_inspection" in match_needs(first)

    def facet_a_before_each_only_league_refuses_a_save_without_a_match(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        resp = inspector_client.post(robot_url(team), FULL_PASS)
        assert resp.status_code == 302 and not Inspection.objects.exists()
        assert match_needs(first) == ["pregame_inspection"]
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(first)})
        assert Inspection.objects.get().occasion == KIND.key(first)
        assert match_needs(first) == []

    # clause: IN-071
    def facet_a_full_inspection_for_the_next_match(self, inspector_client, stage, team):
        first, second = two_matches(stage, team)
        page = inspector_client.get(form_url(team, first)).content.decode()
        assert f'name="occasion" value="{KIND.key(first)}"' in page
        heading = f"Before match {first.label} ({first.home_label} vs {first.away_label})"
        assert escape(heading) in page
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(first)})
        inspection = Inspection.objects.get()
        assert resp.status_code == 302
        assert resp["Location"] == robot_url(team, inspection=inspection.pk)
        assert escape(heading) in inspector_client.get(resp["Location"]).content.decode()
        assert inspection.occasion == KIND.key(first) and inspection.inspected_by is not None
        assert inspection.results.count() > 5  # the normal full checklist
        assert match_needs(first) == [] and match_needs(second) == ["pregame_inspection"]

    # clause: IN-071
    def facet_an_extra_inspection_counts_for_no_match(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        before_each = InspectionPoint.objects.get(league=stage.league, moment="before_each")
        page = inspector_client.get(robot_url(team, new=1, point=before_each.pk)).content.decode()
        assert "Extra inspection: it does not count for a match." in page
        inspector_client.post(robot_url(team), {**FULL_PASS, "point": before_each.pk})
        inspection = Inspection.objects.get()
        assert (inspection.occasion, inspection.point) == ("", before_each)
        assert match_needs(first) == ["pregame_inspection"]
        assert KIND.block(first)  # the match still waits for its own inspection
        page = inspector_client.get(robot_url(team)).content.decode()
        assert "<td>Extra inspection</td>" in page

    # clause: IN-071
    def facet_an_extra_pass_leaves_a_matchs_open_conditions(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        before_each = InspectionPoint.objects.get(league=stage.league, moment="before_each")
        conditional = {"result": "conditional", "conditions": "Tape it"}
        inspector_client.post(
            robot_url(team), {**FULL_PASS, **conditional, "occasion": KIND.key(first)}
        )
        inspector_client.post(robot_url(team), {**FULL_PASS, "point": before_each.pk})
        assert Inspection.objects.count() == 2
        assert match_needs(first) == ["conditions"]

    # clause: IN-071
    def facet_an_extra_conditional_leaves_a_passed_match_cleared(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        before_each = InspectionPoint.objects.get(league=stage.league, moment="before_each")
        conditional = {"result": "conditional", "conditions": "Tape it"}
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(first)})
        inspector_client.post(
            robot_url(team), {**FULL_PASS, **conditional, "point": before_each.pk}
        )
        assert Inspection.objects.count() == 2
        assert match_needs(first) == []

    def facet_a_next_match_on_a_later_day_is_offered_with_its_day(
        self, inspector_client, stage, team
    ):
        tournament = stage.league.tournament
        tz = tournament_tz(tournament)
        day = tournament_today(tournament) + dt.timedelta(days=2)
        start = dt.datetime.combine(day, dt.time(9), tzinfo=tz)
        MatchFactory(stage=stage, home_team=team, scheduled_start=start)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert f"at {start:%H:%M %Z} on {day:%a} {day.day} {day:%b}" in page

    def facet_registering_ahead_for_a_later_match_is_a_deliberate_choice(
        self, inspector_client, stage, team
    ):
        _, second = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(second)})
        assert Inspection.objects.get().occasion == KIND.key(second)

    def facet_resaving_updates_the_same_record_and_a_plain_one_coexists(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        add_daily_point(stage.league)
        key = KIND.key(first)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": key})
        inspector_client.post(
            robot_url(team),
            {**FULL_PASS, "occasion": key, "result": "fail", "crit_handle": "false"},
        )
        inspector_client.post(robot_url(team), FULL_PASS)
        today = tournament_today(stage.league.tournament)
        assert Inspection.objects.filter(inspection_date=today).count() == 2
        assert Inspection.objects.get(occasion=key).result == "fail"

    def facet_a_conditional_pregame_inspection_blocks_until_met(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspector_client.post(
            robot_url(team),
            {
                **FULL_PASS,
                "occasion": KIND.key(first),
                "result": "conditional",
                "conditions": "Tape it",
            },
        )
        assert match_needs(first) == ["conditions"]

    def facet_refused_matches(self, inspector_client, stage, team, case):
        first, _ = two_matches(stage, team)
        if case == "third_team":
            key = KIND.key(MatchFactory(stage=stage))
        elif case == "reported":
            with unlogged_writes("test data: a reported match"):
                Match.objects.filter(pk=first.pk).update(status=Match.Status.COMPLETED)
            key = KIND.key(first)
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": key})
        assert resp.status_code == 400
        assert not Inspection.objects.exists()

    def facet_refused_in_daily_mode(self, inspector_client, stage, team, profile):
        first, _ = today_matches(stage, team)
        point = InspectionPoint.objects.get(league=profile.league)
        point.moment = "daily"
        point.save()
        resp = inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(first)})
        assert resp.status_code == 400 and not Inspection.objects.exists()
        assert "occasion=" not in inspector_client.get(robot_url(team)).content.decode()

    def facet_two_inspections_one_day_only_with_different_matches(self, stage, team):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        InspectionFactory(robot=robot, occasion=KIND.key(first))
        InspectionFactory(robot=robot, occasion=KIND.key(second))
        from django.db import IntegrityError, transaction

        with pytest.raises(IntegrityError), transaction.atomic():
            InspectionFactory(robot=robot, occasion=KIND.key(first))

    def facet_match_page_links_to_the_pregame_form(self, scorer_client, host_client, stage, team):
        first, _ = two_matches(stage, team)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": stage.league.tournament.slug, "number": first.number},
        )
        page = host_client.get(url).content.decode()
        assert "Inspect robot 1 now" in page and f"occasion={KIND.key(first)}" in page

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request, stage, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage, team) as get:  # nothing_is_created_by_opening_the_page
            self.facet_nothing_is_created_by_opening_the_page(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # a_plain_save_records_no_match
            self.facet_a_plain_save_records_no_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # a_before_each_only_league_refuses_a_save_without_a_match
            self.facet_a_before_each_only_league_refuses_a_save_without_a_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # a_full_inspection_for_the_next_match
            self.facet_a_full_inspection_for_the_next_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # an_extra_inspection_counts_for_no_match
            self.facet_an_extra_inspection_counts_for_no_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # an_extra_pass_leaves_a_matchs_open_conditions
            self.facet_an_extra_pass_leaves_a_matchs_open_conditions(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # an_extra_conditional_leaves_a_passed_match_cleared
            self.facet_an_extra_conditional_leaves_a_passed_match_cleared(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # a_next_match_on_a_later_day_is_offered_with_its_day
            self.facet_a_next_match_on_a_later_day_is_offered_with_its_day(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # registering_ahead_for_a_later_match_is_a_deliberate_choice
            self.facet_registering_ahead_for_a_later_match_is_a_deliberate_choice(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # resaving_updates_the_same_record_and_a_plain_one_coexists
            self.facet_resaving_updates_the_same_record_and_a_plain_one_coexists(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # a_conditional_pregame_inspection_blocks_until_met
            self.facet_a_conditional_pregame_inspection_blocks_until_met(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        for p0 in cases("case", ["third_team", "reported"]):
            with facet(request, stage, team) as get:  # refused_matches
                self.facet_refused_matches(
                    inspector_client=get("inspector_client"), stage=stage, team=team, **p0
                )
        with facet(request, stage, team) as get:  # refused_in_daily_mode
            self.facet_refused_in_daily_mode(
                inspector_client=get("inspector_client"),
                stage=stage,
                team=team,
                profile=get("profile"),
            )
        with facet(
            request, stage, team
        ) as get:  # two_inspections_one_day_only_with_different_matches
            self.facet_two_inspections_one_day_only_with_different_matches(stage=stage, team=team)
        with facet(request, stage, team) as get:  # match_page_links_to_the_pregame_form
            self.facet_match_page_links_to_the_pregame_form(
                scorer_client=get("scorer_client"),
                host_client=get("host_client"),
                stage=stage,
                team=team,
            )


def facet_activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match(stage, team):
    from auditlog.models import LogEntry

    first, _ = two_matches(stage, team)
    inspection = InspectionFactory(robot=team.robots.get(), occasion=KIND.key(first))
    entry = LogEntry.objects.filter(object_pk=str(inspection.pk)).first()
    assert entry.additional_data["category"] == "gameplay"
    assert entry.additional_data["involves"]["match_id"] == first.pk


def match_needs(match):
    match = Match.objects.select_related("stage__league__tournament", "home_team", "away_team").get(
        pk=match.pk
    )
    clearance = KIND.clearances([match])[(match.pk, "home")]
    return [str(need) for need in clearance.robots[0].needs]


class TestHistoryAndCorrections:
    """The robot's history lists the inspections with their match; a played match's record is
    final."""

    def play(self, match):
        with unlogged_writes("test data: a played match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)

    def facet_a_plain_save_is_the_daily_points_record(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        add_daily_point(stage.league)
        resp = inspector_client.post(robot_url(team), FULL_PASS, follow=True)
        page = resp.content.decode()
        assert "Checklist saved for the robot (Pass)." in page
        assert "does not count" not in page and "Extra inspection" not in page
        assert resp.context["entry"]["inspection"] == Inspection.objects.get()
        assert "pregame_inspection" in match_needs(first)  # the plain record is the daily point's

    def facet_the_history_lists_pregame_inspections_with_their_match(
        self, inspector_client, stage, team
    ):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        for match in (first, second):
            InspectionFactory(robot=robot, occasion=KIND.key(match), inspection_date=yesterday)
        InspectionFactory(robot=robot, inspection_date=yesterday)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert f"Before match {first.label}" in page and f"Before match {second.label}" in page
        assert page.count("data-inspection=") == 3

    # clause: IN-04.ro-2
    # clause: IN-04.ro-3
    def facet_nobody_edits_a_played_pregame_inspection(
        self, host_client, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspection = InspectionFactory(robot=team.robots.get(), occasion=KIND.key(first))
        self.play(first)
        for client in (host_client, inspector_client):
            resp = client.post(
                robot_url(team),
                {**FULL_PASS, "occasion": KIND.key(first), "result": "fail"},
            )
            assert resp.status_code == 400  # a played match cannot be inspected again
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def facet_new_inspection_for_a_played_match_opens_no_form_without_the_match(
        self, inspector_client, stage, team
    ):
        # "New inspection" on a match record whose match was played since: the page must not
        # open the form, where saving would replace the extra inspection.
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(robot=robot, occasion=KIND.key(first), inspection_date=today)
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

    def facet_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
        self, host_client, stage, team
    ):
        first, second = two_matches(stage, team)
        host_client.post(
            robot_url(team),
            {
                **FULL_PASS,
                "occasion": KIND.key(first),
                "result": "conditional",
                "conditions": "Tape it",
            },
        )
        clear = reverse(
            "inspection:robot_clear",
            kwargs={"slug": stage.league.tournament.slug, "team_pk": team.pk},
        )
        inspection = Inspection.objects.get(robot__team=team, occasion=KIND.key(first))
        host_client.post(clear, {"robot": 1, "inspection": inspection.pk, "clear_note": "checked"})
        # Clearing does not count as the second game's pre-game inspection.
        assert match_needs(second) == ["pregame_inspection"]
        page = host_client.get(
            reverse(
                "soccer:match_edit",
                kwargs={"slug": stage.league.tournament.slug, "number": second.number},
            )
        ).content.decode()
        assert "Inspect robot 1 now" in page

    @pytest.mark.django_db
    def test_scenarios(self, request, stage, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage, team) as get:  # a_plain_save_is_the_daily_points_record
            self.facet_a_plain_save_is_the_daily_points_record(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # the_history_lists_pregame_inspections_with_their_match
            self.facet_the_history_lists_pregame_inspections_with_their_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # nobody_edits_a_played_pregame_inspection
            self.facet_nobody_edits_a_played_pregame_inspection(
                host_client=get("host_client"),
                inspector_client=get("inspector_client"),
                stage=stage,
                team=team,
            )
        with facet(
            request, stage, team
        ) as get:  # new_inspection_for_a_played_match_opens_no_form_without_the_match
            self.facet_new_inspection_for_a_played_match_opens_no_form_without_the_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # after_the_committee_clears_a_conditional_the_panel_offers_inspect_now
            self.facet_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
                host_client=get("host_client"), stage=stage, team=team
            )


def facet_the_pregame_count_needs_every_fielded_robot_inspected(profile, league, stage, team):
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
        robot=rival.robots.get(number=1), occasion=KIND.key(match), inspection_date=day
    )
    InspectionFactory(
        robot=rival.robots.get(number=2), occasion=KIND.key(match), inspection_date=day
    )
    InspectionFactory(
        robot=team.robots.get(number=1), occasion=KIND.key(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 1  # robot 2 of the home team is not yet
    InspectionFactory(
        robot=team.robots.get(number=2), occasion=KIND.key(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 0


@pytest.mark.django_db
def test_scenarios(request, stage, league, team):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(
        request, stage, league, team
    ) as get:  # activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match
        facet_activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match(
            stage=stage, team=team
        )
    with facet(
        request, stage, league, team
    ) as get:  # the_pregame_count_needs_every_fielded_robot_inspected
        facet_the_pregame_count_needs_every_fielded_robot_inspected(
            profile=get("profile"), league=league, stage=stage, team=team
        )


class TestPlainRobotLink:
    """Q37: the robot's page in a "before each match" league lists its records; a form opens
    only through "Inspect for this match" or "Extra inspection"."""

    # clause: IN-04.q37-1
    # clause: IN-071
    def facet_a_record_today_shows_the_list_and_the_matches_still_to_inspect_not_a_form(
        self, inspector_client, stage, team
    ):
        first, second = today_matches(stage, team)
        record = InspectionFactory(
            robot=team.robots.get(),
            occasion=KIND.key(first),
            inspection_date=tournament_today(stage.league.tournament),
            notes="checked at the desk",
        )
        resp = inspector_client.get(robot_url(team))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert [h["inspection"] for h in resp.context["sections"][0]["history"]] == [record]
        assert f"?robot=1&amp;inspection={record.pk}" in page
        assert f"Before match {first.label}" in page
        new_url = robot_url(team, new=1, occasion=KIND.key(second))
        assert f'href="{new_url}">Inspect for this match</a>' in page.replace("&amp;", "&")
        assert f'occasion={quote(KIND.key(first))}"' not in page  # passed: nothing more to do

    # clause: IN-04.q37-2
    def facet_new_inspection_opens_the_form_for_the_next_match(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        InspectionFactory(
            robot=team.robots.get(),
            occasion=KIND.key(first),
            inspection_date=tournament_today(stage.league.tournament),
        )
        # A league that inspects only before each match has no inspection without a match.
        resp = inspector_client.get(robot_url(team, new=1))
        assert resp.status_code == 302 and resp["Location"] == form_url(team, first)
        page = inspector_client.get(resp["Location"]).content.decode()
        assert 'id="insp-form"' in page
        assert f'name="occasion" value="{KIND.key(first)}"' in page
        inspector_client.post(robot_url(team), FULL_PASS)
        assert Inspection.objects.filter(occasion="").count() == 0

    # clause: IN-04.q37-3
    def facet_without_a_record_today_the_page_still_opens_no_form(
        self, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        record = InspectionFactory(
            robot=team.robots.get(), occasion=KIND.key(first), inspection_date=yesterday
        )
        resp = inspector_client.get(robot_url(team))
        page = resp.content.decode()
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert [h["today"] for h in resp.context["sections"][0]["history"]] == [False]
        assert f"?robot=1&amp;inspection={record.pk}" in page

    def facet_hiding_the_comparison_without_javascript_keeps_the_record(
        self, inspector_client, stage, team
    ):
        # A match record of an earlier day, compared: the no-JavaScript "Hide the comparison"
        # link goes back to the record, not to a form.
        first, _ = two_matches(stage, team)
        inspector_client.post(robot_url(team), {**FULL_PASS, "occasion": KIND.key(first)})
        record = Inspection.objects.get(occasion=KIND.key(first))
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

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request, stage, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(
            request, stage, team
        ) as get:  # a_record_today_shows_the_list_and_the_matches_still_to_inspect_not_a_form
            self.facet_a_record_today_shows_the_list_and_the_matches_still_to_inspect_not_a_form(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # new_inspection_opens_the_form_for_the_next_match
            self.facet_new_inspection_opens_the_form_for_the_next_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # without_a_record_today_the_page_still_opens_no_form
            self.facet_without_a_record_today_the_page_still_opens_no_form(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # hiding_the_comparison_without_javascript_keeps_the_record
            self.facet_hiding_the_comparison_without_javascript_keeps_the_record(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
