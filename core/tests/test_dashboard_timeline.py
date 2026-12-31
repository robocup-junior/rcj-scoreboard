"""Shape 45: the staff dashboard as a timeline (``core.dashboard``)."""

import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.dashboard.context import phase_of
from core.dashboard.schedule import day_view, weeks_view
from core.publish.state import set_published
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    make_applicant,
    make_event_block,
)
from documents.tests.factories import DocumentFactory
from inspection.status import rows
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from interviews.status import counting_scores_qs
from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match

pytestmark = pytest.mark.django_db


def _dates(tournament, first: int, last: int):
    """Move ``tournament`` to run from ``first`` to ``last`` days from its own today."""
    today = timezone.now().astimezone(ZoneInfo(tournament.timezone)).date()
    tournament.start_date = today + dt.timedelta(days=first)
    tournament.end_date = today + dt.timedelta(days=last)
    tournament.save(update_fields=["start_date", "end_date"])
    return today


def _dashboard(client, tournament, **query):
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    response = client.get(url, query)
    assert response.status_code == 200
    return response


@pytest.mark.parametrize(
    "utc_day, expected",
    [
        (7, ("upcoming", "1 day to go")),
        (8, ("live", "Day 1 of 3")),  # already the 9th in Auckland
        (10, ("live", "Day 3 of 3")),
        (11, ("past", "Finished")),
    ],
)
def test_the_phase_follows_the_tournaments_own_calendar(utc_day, expected):
    tournament = SimpleNamespace(
        timezone="Pacific/Auckland",
        start_date=dt.date(2027, 4, 9),
        end_date=dt.date(2027, 4, 11),
    )
    now = dt.datetime(2027, 4, utc_day, 13, 0, tzinfo=dt.UTC)
    assert phase_of(tournament, now) == expected


def test_a_committee_counts_only_its_own_sport_and_empty_rings_are_left_out(
    client_for, host_client, tournament
):
    _dates(tournament, 0, 1)
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="rescue")
    stage = StageFactory(league=soccer)
    now = timezone.now()
    report_match(MatchFactory(stage=stage, scheduled_start=now), 1, 0)
    MatchFactory(stage=stage, scheduled_start=now)
    MatchFactory(stage=stage, scheduled_start=now + dt.timedelta(days=1))  # not today's

    def rings(client):
        found = _dashboard(client, tournament).context["rings"]
        return {ring.label: (ring.done, ring.total) for ring in found}

    # No documents, interviews, inspection or runs: only the matches have something to count.
    assert rings(host_client) == {"Results entered today": (1, 2)}
    assert rings(client_for("soccer.committee")) == {"Results entered today": (1, 2)}
    assert rings(client_for("rescue.committee")) == {}
    # With no ring the page still says its counts are from the last reload.
    html = _dashboard(client_for("rescue.committee"), tournament).content.decode()
    assert "Counts as of the last reload" in html


def test_a_day_that_is_not_the_tournaments_falls_back_to_today(tournament):
    today = _dates(tournament, -1, 1)
    now = timezone.now()
    for requested, shown in [
        ((today + dt.timedelta(days=1)).isoformat(), today + dt.timedelta(days=1)),
        ((today + dt.timedelta(days=9)).isoformat(), today),
        ("nonsense", today),
    ]:
        assert day_view(tournament, requested=requested, now=now)["day"] == shown, requested


def test_the_day_folds_past_hours_marks_what_is_on_and_merges_empty_hours(tournament):
    tournament.timezone = "UTC"
    tournament.start_date, tournament.end_date = dt.date(2027, 4, 9), dt.date(2027, 4, 11)
    tournament.save(update_fields=["timezone", "start_date", "end_date"])
    day = dt.date(2027, 4, 10)
    items = [
        make_event_block(
            tournament=tournament,
            kind="ceremony",
            name=name,
            date=day,
            starts_at=dt.time(hour, 0),
            ends_at=dt.time(hour, 30),
        )
        for name, hour in (("Briefing", 9), ("Talk", 13), ("Wrap-up", 16))
    ]
    set_published(items, "publish")
    stage = StageFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    MatchFactory(
        stage=stage,
        field=FieldFactory(tournament=tournament),
        scheduled_start=dt.datetime(2027, 4, 10, 10, 50, tzinfo=dt.UTC),
        duration=dt.timedelta(minutes=20),
    )

    now = dt.datetime(2027, 4, 10, 11, 5, tzinfo=dt.UTC)
    view = day_view(tournament, requested="", now=now)

    def shown(bands):
        return [
            band["now"]
            if "now" in band
            else (
                band["hour"],
                band.get("until"),
                [(i["title"], i["state"]) for c in band["cells"] for i in c["items"]],
            )
            for band in bands
        ]

    assert view["columns"] == ["Soccer", "Calendar items"]
    assert view["past_hours"] == "09:00 to 11:00"
    assert shown(view["past"]) == [("09:00", None, [("Briefing", "over")]), ("10:00", None, [])]
    (started, marker, *coming) = shown(view["bands"])
    # The match began at 10:50: still on, so it stands in the current hour, above the now line.
    assert started[0] == "11:00" and [state for _, state in started[2]] == ["now"]
    assert marker == "11:05 UTC"
    assert coming == [
        ("12:00", None, []),
        ("13:00", None, [("Talk", "")]),
        ("14:00", "16:00", []),
        ("16:00", None, [("Wrap-up", "")]),
    ]


def test_the_day_groups_a_leagues_matches_of_one_hour_except_those_on_now(tournament):
    tournament.timezone = "UTC"
    tournament.start_date = tournament.end_date = dt.date(2027, 4, 10)
    tournament.save(update_fields=["timezone", "start_date", "end_date"])
    stages = [
        StageFactory(league=LeagueFactory(tournament=tournament, abbrev=abbrev, order=order))
        for order, abbrev in enumerate(("SIR", "SV"), start=100)
    ]
    for stage, minutes in ((stages[0], (0, 0, 180, 200)), (stages[1], (180,))):
        for minute in minutes:
            MatchFactory(
                stage=stage,
                field=FieldFactory(tournament=tournament),
                scheduled_start=dt.datetime(2027, 4, 10, 10, tzinfo=dt.UTC)
                + dt.timedelta(minutes=minute),
                duration=dt.timedelta(minutes=20),
            )

    view = day_view(tournament, requested="", now=dt.datetime(2027, 4, 10, 10, 5, tzinfo=dt.UTC))
    items = {b["hour"]: b["cells"][0]["items"] for b in view["bands"] if b.get("cells")}
    assert [(i["state"], "rows" in i) for i in items["10:00"]] == [("now", False)] * 2
    assert [
        (i["league"], i["time"], i.get("last"), len(i.get("rows", [0]))) for i in items["13:00"]
    ] == [("SIR", "13:00", "13:20", 2), ("SV", "13:00", None, 1)]


def _judged_leagues(tournament):
    """A soccer and a rescue league with a team, a document, an interview and inspection (the
    rescue one before each run, so the to-do list judges it too)."""
    out = []
    for sport, mode in (("soccer", "daily"), ("rescue", "every_game")):
        league = LeagueFactory(tournament=tournament, league_type=sport)
        team = TeamFactory(league=league)
        DocumentFactory(league=league)
        LeagueInspectionFactory(league=league, robots_per_team=1, mode=mode)
        out.append((league, team, InterviewFactory(league=league, interviewers_per_team=1)))
    return out


def test_leagues_read_together_keep_their_own_inspections_and_scores(host_client, tournament):
    today = _dates(tournament, 0, 1)
    (soccer, team, interview), (rescue, _, other) = _judged_leagues(tournament)
    InspectionFactory(robot=RobotFactory(team=team, number=1), inspection_date=today)
    score_by_title(interview, team, interviewer_user(tournament), {})

    def judged(*leagues):
        return [(row.league.pk, row.team.pk, row.status) for row in rows(tournament, leagues)]

    assert judged(soccer, rescue) == judged(soccer) + judged(rescue)
    assert [status for _, _, status in judged(soccer, rescue)] == ["ok", "missing"]
    assert counting_scores_qs(interview, other).count() == 1
    assert counting_scores_qs(other).count() == 0
    found = _dashboard(host_client, tournament).context["rings"]
    rings = {ring.label: (ring.done, ring.total) for ring in found}
    assert rings["Inspection cleared"] == (1, 2)
    assert rings["Interview scores"] == (1, 2)


def test_a_committee_sees_no_to_do_that_only_another_sports_staff_can_do(client_for, tournament):
    _dates(tournament, 30, 31)
    InterviewFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    LeagueFactory(tournament=tournament, league_type="rescue")
    soccer_only = {"tournament:referees", "interviews:soccer:no_interviewers"}

    def keys(role):
        panel = _dashboard(client_for(role), tournament).context["todo_panel"]
        groups = [rows for _, _, rows in panel.groups] + [rows for _, rows in panel.held_back]
        return {row.item.key for found in groups for row in found}

    assert soccer_only <= keys("soccer.committee")
    assert not soccer_only & keys("rescue.committee")


def test_a_changed_note_stays_a_to_do_beside_the_waiting_applications(host_client, tournament):
    _dates(tournament, 30, 31)
    make_applicant(tournament=tournament, referee=False)
    changed = make_applicant(
        tournament=tournament,
        referee=False,
        status="approved",
        application_note="Arriving late",
        application_decided={"note": ""},
        note_changed_at=timezone.now(),
    )

    response = _dashboard(host_client, tournament)

    assert response.context["applications_waiting"] == 1
    keys = [row.item.key for row in response.context["needs"]["rows"]]
    assert f"volunteers:changes:{changed.pk}" in keys
    assert not [key for key in keys if key.startswith("volunteers:applications:")]


def test_empty_weeks_merge_and_passed_deadlines_fold(league):
    tournament = league.tournament
    today = _dates(tournament, 70, 72)
    now = timezone.now()
    DocumentFactory(league=league, name="Poster", default_deadline=now - dt.timedelta(days=1))
    DocumentFactory(league=league, name="TDP", default_deadline=now + dt.timedelta(days=28))

    view = weeks_view(
        tournament, staff=StaffSnapshot(everything=True), leagues=[league], todos=[], now=now
    )

    filled = [week for week in view["weeks"] if week["entries"]]
    assert [week["entries"][0]["text"].split()[0] for week in filled] == ["TDP", "Tournament"]
    # This week, the gap, TDP's week, the gap, the start week: far fewer than eleven rows.
    assert len(view["weeks"]) == 5
    assert view["weeks"][0]["first"] <= today
    assert [entry["text"].split()[0] for entry in view["past"]] == ["Poster"]


def test_podiums_show_shared_places_only_once_the_ranking_is_published(host_client, league):
    tournament = league.tournament
    _dates(tournament, -3, -2)
    LeagueInspectionFactory(league=league)
    stage = StageFactory(league=league)
    match = report_match(MatchFactory(stage=stage), 1, 1)
    for team in (match.home_team, match.away_team):
        StageEntryFactory(stage=stage, team=team)

    assert _dashboard(host_client, tournament).context["podiums"] == []

    league.final_ranking_published_at = timezone.now()
    league.save(update_fields=["final_ranking_published_at"])
    (podium,) = _dashboard(host_client, tournament).context["podiums"]
    assert [place for place, _team in podium["places"]] == [1, 1]
    found = _dashboard(host_client, tournament).context["rings"]
    # A daily check has no total for the whole tournament.
    assert "Inspection cleared" not in [ring.label for ring in found]

    # A stage added after publishing is no final ranking until it is played out: here the first
    # of two Swiss rounds is.
    later = StageFactory(league=league, stage_type="swiss")
    SoccerStageConfigFactory(stage=later, swiss_rounds=2)
    teams = {"home_team": match.home_team, "away_team": match.away_team}
    for team in teams.values():
        StageEntryFactory(stage=later, team=team)
    first = StageRoundFactory(stage=later, index=1, paired_at=timezone.now())
    report_match(MatchFactory(stage=later, stage_round=first, **teams), 1, 0)
    assert _dashboard(host_client, tournament).context["podiums"] == []


def test_needs_you_names_three_to_dos_whatever_the_list_below_is_filtered_to(
    host_client, tournament, monkeypatch
):
    import core.views.tournament as views

    _dates(tournament, 30, 31)
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True))
    items = [
        ctx.item(
            step="teams",
            key=f"own{i}",
            league=None,
            stage=None,
            phase=i,
            title=f"To-do {i}",
            hint="",
            url=None,
            cap=None,
            required=i != 0,
            due=timezone.now() + dt.timedelta(days=5 - i),
            done=False,
        )
        for i in range(5)
    ]
    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: {None: items})

    for query in ({}, {"wide": "off"}):
        needs = _dashboard(host_client, tournament, **query).context["needs"]
        # The soonest needed ones; the optional one is not named.
        assert [row.item.key for row in needs["rows"]] == ["own4", "own3", "own2"], query
        assert (needs["needed"], needs["open"]) == (4, 5), query


def test_the_query_count_does_not_grow_with_matches_or_leagues(host_client, tournament):
    _dates(tournament, 0, 1)

    def add_leagues():
        for league, _team, _interview in _judged_leagues(tournament):
            if league.league_type == "soccer":
                stage = StageFactory(league=league)
                MatchFactory(stage=stage, scheduled_start=timezone.now())
        return stage

    def count():
        with CaptureQueriesContext(connection) as queries:
            _dashboard(host_client, tournament)
        return len(queries)

    stage = add_leagues()
    add_leagues()
    _dashboard(host_client, tournament)  # first visit: preferences and other once-only rows
    before = count()
    for _ in range(5):
        MatchFactory(stage=stage, scheduled_start=timezone.now())
    add_leagues()
    assert count() <= before
