"""The demo seed: safe to re-run, and it leaves teams uninspected for "Due today"."""

import pytest
from django.core.management import CommandError, call_command

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from inspection.models import Inspection, InspectionPoint, Photo

pytestmark = pytest.mark.django_db


def seeded_tournament():
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, league_type="soccer", name="Soccer Open")
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", name="Rescue Line")
    for league, count in ((soccer, 12), (rescue, 6)):
        for _ in range(count):
            TeamFactory(league=league)
    return tournament, soccer, rescue


def counts(tournament):
    inspections = Inspection.objects.filter(robot__team__league__tournament=tournament)
    return {
        "inspections": inspections.count(),
        "pass": inspections.filter(result="pass").count(),
        "fail": inspections.filter(result="fail").count(),
        "conditional": inspections.filter(result="conditional", cleared_at__isnull=True).count(),
        "points": InspectionPoint.objects.filter(league__tournament=tournament).count(),
        "photos": Photo.objects.filter(tournament=tournament).count(),
    }


def test_refuses_without_debug():
    tournament, *_ = seeded_tournament()
    with pytest.raises(CommandError):
        call_command("seed_inspection_demo", slug=tournament.slug)


def test_refuses_an_archived_tournament():
    tournament, *_ = seeded_tournament()
    tournament.is_archived = True
    tournament.save()
    with pytest.raises(CommandError, match="archived"):
        call_command("seed_inspection_demo", slug=tournament.slug, force=True)
    assert counts(tournament)["inspections"] == 0


def test_seeds_statuses_and_rerun_adds_nothing(capsys):
    tournament, soccer, _rescue = seeded_tournament()
    call_command("seed_inspection_demo", slug=tournament.slug, force=True)
    first = counts(tournament)
    # Soccer: 12 teams x 2 robots; rescue: 6 teams x 1 robot.
    assert first["pass"] == 6 * 2 + 3
    assert first["fail"] == 2 * 2 + 1
    assert first["conditional"] == 2 + 1
    assert first["points"] == 2
    assert first["photos"] >= 3
    assert soccer.teams.filter(robots__inspections__isnull=True).exists()
    assert "passed" in capsys.readouterr().out
    call_command("seed_inspection_demo", slug=tournament.slug, force=True)
    assert counts(tournament) == first


def test_seeded_photos_fill_the_slots_of_the_checklist():
    tournament, soccer, rescue = seeded_tournament()
    call_command("seed_inspection_demo", slug=tournament.slug, force=True)
    robot_photos = Photo.objects.filter(robot__isnull=False)
    assert set(robot_photos.filter(robot__team__league=soccer).values_list("slot", flat=True)) == {
        "top",
        "front",
        "bottom",
    }
    assert set(robot_photos.filter(robot__team__league=rescue).values_list("slot", flat=True)) == {
        "robot"
    }
    assert Photo.objects.filter(team__league=soccer).count() == 1  # the checklist wants one
