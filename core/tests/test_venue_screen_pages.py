"""The venue screen's pages (``core.calendar.screen.pages``): panels packed onto a shape."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core.calendar.screen import interview_door, pages
from core.calendar.screen_setting import (
    INTERVIEWS,
    NEXT,
    RESULTS,
    STANDINGS,
    Setting,
    Shape,
)
from core.models import Stage, TeamEvent, tournament_tz
from core.publish.state import set_published
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from rescue.models import RescuePublishedRound, RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
from soccer.fixtures import generate_single_elim
from soccer.models import Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match

pytestmark = pytest.mark.django_db


def _at(t, hour, minute=0):
    return datetime.datetime.combine(
        t.start_date, datetime.time(hour, minute), tzinfo=tournament_tz(t)
    )


def _lines(found, title):
    return [
        row for page in found for s in page.sections if s["title"] == title for row in s["rows"]
    ]


def _event(t, kind, name, start, minutes, team, place):
    event = TeamEvent.objects.create(
        tournament=t,
        kind=kind,
        name=name,
        public=True,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=minutes),
    )
    event.teams.add(team)
    event.fields.add(place)
    return event


def test_the_next_panel_marks_now_and_fills_the_shapes_columns(public_tournament, stage):
    t = public_tournament
    field = FieldFactory(tournament=t, name="T1")
    for hour in (10, 11, 12, 13):
        MatchFactory(
            stage=stage,
            field=field,
            scheduled_start=_at(t, hour),
            duration=datetime.timedelta(minutes=20),
        )
    setting = Setting(leagues=(stage.league,), panels=(NEXT,))
    shape = Shape()
    # Now marks the slot playing and finished slots drop out.
    (page,) = pages(t, setting, shape, now=_at(t, 11, 5))
    (section,) = page.sections
    assert [(row["time"], row["now"]) for row in section["rows"]] == [
        ("11:00", True),
        ("12:00", False),
    ]
    quiet = Setting(leagues=(stage.league,), panels=(NEXT,), now_mark=False)
    (page,) = pages(t, quiet, shape, now=_at(t, 11, 5))
    assert not any(row["now"] for row in page.sections[0]["rows"])
    (page,) = pages(t, setting, shape, now=_at(t, 13, 30))
    assert page.sections == []

    # Sections fill the shape's columns and continue under their heading.
    for n in range(30):
        MatchFactory(
            stage=stage,
            field=FieldFactory(tournament=t, name=f"Field {n + 1:02d}"),
            scheduled_start=_at(t, 14),
        )
    setting = Setting(leagues=(stage.league,), panels=(NEXT,), per_location=1)
    for shape, columns in [(Shape("42", "landscape"), {1, 2}), (Shape("42", "portrait"), {1})]:
        found = pages(t, setting, shape, now=_at(t, 13, 45))
        placed = [s for page in found for s in page.sections]
        assert {s["column"] for s in placed} == columns, shape
        assert all(s["line"] + s["span"] - 1 <= shape.rows for s in placed), shape
        assert all(s["span"] == len(s["rows"]) + 1 for s in placed), shape
        assert [s["more"] for s in placed] == [False] + [True] * (len(placed) - 1), shape
        assert sum(len(s["rows"]) for s in placed) == 30, shape
        assert len(found) == -(-30 // (shape.columns * shape.rows - shape.columns)), shape


def test_interviews_count_in_each_room_and_the_door_follows_published_slots(
    public_tournament, league
):
    t = public_tournament
    team = TeamFactory(league=league)
    room_a = FieldFactory(tournament=t, group="room", name="Room A")
    room_b = FieldFactory(tournament=t, group="room", name="Room B")
    first = _event(t, "interview", "First", _at(t, 10), 20, team, room_a)
    second = _event(t, "interview", "Second", _at(t, 10, 30), 20, team, room_b)
    both = _event(t, "interview", "Both", _at(t, 11), 20, team, room_a)
    both.fields.add(room_b)
    set_published([first, second, both], "publish")
    setting = Setting(leagues=(league,), panels=(INTERVIEWS,), per_location=1)
    # An interview in two rooms counts in each room.
    (page,) = pages(t, setting, Shape(), now=_at(t, 9))
    assert [row["title"] for row in _lines([page], "Interviews")] == [
        f"First · {team.name}",
        f"Second · {team.name}",
    ]
    (page,) = pages(t, setting, Shape(), now=_at(t, 10, 55))
    assert [row["title"] for row in _lines([page], "Interviews")] == [f"Both · {team.name}"]

    # The door follows the published slots across a gap.
    room = FieldFactory(tournament=t, group="room")
    other = FieldFactory(tournament=t, group="room")
    door_first = TeamFactory(league=league)
    door_second = TeamFactory(league=LeagueFactory(tournament=t))
    a = _event(t, "interview", "First", _at(t, 10), 20, door_first, room)
    b = _event(t, "interview", "Second", _at(t, 10, 30), 20, door_second, room)
    elsewhere = _event(t, "interview", "Other", _at(t, 10, 21), 5, door_first, other)
    set_published([a, b, elsewhere], "publish")
    # Moving the first interview and swapping its team are still draft edits.
    a.fields.set([other])
    a.teams.set([door_second])
    a.starts_at, a.ends_at = _at(t, 11), _at(t, 11, 20)
    a.save()

    def names(clock):
        door = interview_door(t, room, clock)
        return [[item["teams"] for item in door[key]] for key in ("current", "upcoming")]

    assert names(_at(t, 9)) == [[], [door_first.name]]
    assert names(_at(t, 10)) == [[door_first.name], [door_second.name]]
    assert names(_at(t, 10, 20)) == [[], [door_second.name]]
    assert names(_at(t, 10, 30)) == [[door_second.name], []]
    assert names(_at(t, 10, 50)) == [[], []]


def test_the_results_and_standings_panels_show_only_what_is_published(public_tournament, stage):
    t = public_tournament
    # Results: a Rescue score only of a published round.
    league = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    rescue_stage = StageFactory(
        league=league, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
    )
    shown_round, held_round = (RescueRoundFactory(stage=rescue_stage, name=n) for n in ("R1", "R2"))
    for rnd, field, score, hour in (
        (shown_round, "Arena 1", 120, 9),
        (held_round, "Arena 2", 80, 10),
    ):
        RescueRunFactory(
            stage=rescue_stage,
            round=rnd,
            team=TeamFactory(league=league, name=f"Team {rnd.name}"),
            field=RescueFieldFactory(tournament=t, name=field),
            start_time=_at(t, hour),
            status=RescueRun.Status.SCORED,
            score=score,
        )
    RescuePublishedRound.objects.create(stage=rescue_stage, round=shown_round)
    setting = Setting(leagues=(league,), panels=(RESULTS,))
    (page,) = pages(t, setting, Shape(), now=_at(t, 12))
    (section,) = page.sections
    assert [(row["title"], row["score"], row["where"]) for row in section["rows"]] == [
        ("Team R1 · R1", "120 points", "Arena 1")
    ]

    # Standings show the top rows of the latest stage; a league without a published Overall
    # ranking has no section.
    teams = [TeamFactory(league=stage.league, name=f"Place {n}") for n in range(1, 6)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            MatchFactory(
                stage=stage,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=0,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
    setting = Setting(leagues=(stage.league, league), panels=(STANDINGS,), standings_top=3)
    with CaptureQueriesContext(connection) as read:
        (page,) = pages(t, setting, Shape(), now=_at(t, 12))
    # Standings alone read no schedule, so no calendar item either.
    assert not [q for q in read.captured_queries if TeamEvent._meta.db_table in q["sql"]]
    (section,) = page.sections
    assert section["kind"] == "soccer"
    assert [
        (r["place"], r["team"], r["wdl"], r["goals"], r["points"]) for r in section["rows"]
    ] == [
        ("1", "Place 1", "4-0-0", "8:0", 12),
        ("2", "Place 2", "3-0-1", "6:2", 9),
        ("3", "Place 3", "2-0-2", "4:4", 6),
    ]

    # The standings of a finished knockout show its places.
    knockout = StageFactory(
        league=LeagueFactory(tournament=t), stage_type="single_elim", name="Finals"
    )
    SoccerStageConfigFactory(stage=knockout, se_bracket_size=2)
    for seed, name in enumerate(("Alpha", "Beta"), start=1):
        StageEntryFactory(
            stage=knockout, team=TeamFactory(league=knockout.league, name=name), seed=seed
        )
    (final,) = generate_single_elim(knockout)
    report_match(final, 3, 1)
    setting = Setting(leagues=(knockout.league,), panels=(STANDINGS,))
    # A knockout's places stay internal until the final ranking is published (S08b).
    (page,) = pages(t, setting, Shape(), now=_at(t, 12))
    assert page.sections == []
    knockout.league.final_ranking_published_at = timezone.now()
    knockout.league.save(update_fields=["final_ranking_published_at"])
    (page,) = pages(t, setting, Shape(), now=_at(t, 12))
    (section,) = page.sections
    assert (section["kind"], section["detail"]) == ("ranking", "Finals")
    assert [(r["place"], r["team"], r["how"]) for r in section["rows"]] == [
        ("1", "Alpha", "Won the final"),
        ("2", "Beta", "Lost the final"),
    ]
