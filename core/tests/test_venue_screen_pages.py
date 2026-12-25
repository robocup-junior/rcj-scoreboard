"""The venue screen's pages (``core.calendar.screen.pages``): panels packed onto a shape."""

import datetime
from itertools import cycle

import pytest
from django.utils import timezone

from core.calendar.screen import interview_door, pages
from core.calendar.screen_setting import (
    COMBINED,
    INTERVIEWS,
    NEXT,
    RESULTS,
    STANDINGS,
    Setting,
    Shape,
)
from core.models import Stage, Team, TeamEvent, tournament_tz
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
from soccer.fixtures.generate import generate_fixtures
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


def _big_venue(t):
    """227 teams: four soccer leagues on 10 fields, three Rescue leagues on 6 arenas, OnStage on
    2 stages, 3 interview rooms; every location busy from 9:00 to 17:00."""
    sizes = {
        ("soccer", "SIR"): 34,
        ("soccer", "SV"): 34,
        ("soccer", "SESK"): 34,
        ("soccer", "SEIR"): 34,
        ("rescue", "RL"): 20,
        ("rescue", "RLE"): 20,
        ("rescue", "RM"): 20,
        ("onstage", "OS"): 31,
    }
    teams = {}
    for (kind, abbrev), size in sizes.items():
        league = LeagueFactory(tournament=t, abbrev=abbrev, league_type=kind)
        teams[league] = Team.objects.bulk_create(
            Team(league=league, name=f"{abbrev} team {n}") for n in range(size)
        )
    assert sum(len(group) for group in teams.values()) == 227
    soccer = [lg for lg in teams if lg.league_type == "soccer"]
    rescue = [lg for lg in teams if lg.league_type == "rescue"]
    (onstage,) = [lg for lg in teams if lg.league_type == "onstage"]

    fields = [FieldFactory(tournament=t, name=f"Soccer {n + 1}") for n in range(10)]
    stages = {lg: StageFactory(league=lg) for lg in soccer}
    matches, sequence = [], 0
    for n, field in enumerate(fields):
        league = soccer[n % len(soccer)]
        pairs = cycle(zip(teams[league][0::2], teams[league][1::2], strict=False))
        for slot in range(48):
            start = _at(t, 9) + datetime.timedelta(minutes=10 * slot)
            home, away = next(pairs)
            sequence += 1
            played = start + datetime.timedelta(minutes=10) <= _at(t, 11, 2)
            matches.append(
                MatchFactory.build(
                    stage=stages[league],
                    tournament=t,
                    sequence=sequence,
                    code=f"M{sequence}",
                    home_team=home,
                    away_team=away,
                    field=field,
                    scheduled_start=start,
                    duration=datetime.timedelta(minutes=10),
                    status=Match.Status.COMPLETED if played else Match.Status.SCHEDULED,
                    home_goals=2 if played else None,
                    away_goals=1 if played else None,
                )
            )
    Match.objects.bulk_create(matches)

    arenas = [RescueFieldFactory(tournament=t, name=f"Arena {n + 1}") for n in range(6)]
    runs = []
    for n, arena in enumerate(arenas):
        league = rescue[n % len(rescue)]
        stage = StageFactory(
            league=league, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
        )
        rnd = RescueRoundFactory(stage=stage, slot_minutes=10)
        stage_runs = [
            RescueRun(
                stage=stage,
                round=rnd,
                team=teams[league][slot % len(teams[league])],
                field=arena,
                start_time=_at(t, 9) + datetime.timedelta(minutes=10 * slot),
            )
            for slot in range(48)
        ]
        RescueRun.assign_references(stage, stage_runs)
        runs.extend(stage_runs)
    RescueRun.objects.bulk_create(runs)

    shown = []
    for n in range(2):
        place = FieldFactory(tournament=t, group="other", name=f"Stage {n + 1}")
        for slot in range(24):
            team = teams[onstage][(2 * slot + n) % len(teams[onstage])]
            start = _at(t, 9) + datetime.timedelta(minutes=20 * slot)
            shown.append(
                _event(t, "presentation", f"Performance {team.name}", start, 20, team, place)
            )
    everyone = [team for group in teams.values() for team in group]
    for n in range(3):
        room = FieldFactory(tournament=t, group="room", name=f"Room {n + 1}")
        for slot in range(24):
            team = everyone[(3 * slot + n) * 3 % len(everyone)]
            start = _at(t, 9) + datetime.timedelta(minutes=20 * slot)
            shown.append(_event(t, "interview", "Interview", start, 20, team, room))
    set_published(shown, "publish")


@pytest.mark.sweep  # ~20 s of bulk setup: the packing rules are also covered by the small tests below
@pytest.mark.audit_unlogged("test data: a venue's full day, written in bulk to stay fast")
def test_a_big_venue_fits_four_pages_of_a_42_inch_widescreen(public_tournament):
    """The benchmark: every league in one list, the default panels, one minute at 15 s a page."""
    t = public_tournament
    _big_venue(t)
    setting = Setting(leagues=tuple(t.leagues.order_by("order", "name")), mode=COMBINED)
    found = pages(t, setting, Shape("42", "landscape"), now=_at(t, 11, 2))
    assert len(found) <= 4
    # Up next: the slot playing now and the next one on each of 10 fields, 6 arenas, 2 stages.
    upcoming = _lines(found, "Up next")
    assert len(upcoming) == 36
    assert sum(row["now"] for row in upcoming) == 18
    assert len(_lines(found, "Interviews")) == 6
    # Only soccer has public results: Rescue publishes no round here.
    results = _lines(found, "Results")
    assert len(results) == 10
    assert {row["score"] for row in results} == {"2 : 1"}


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
    (page,) = pages(t, setting, Shape(), now=_at(t, 12))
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
    (final,) = generate_fixtures(knockout)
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
