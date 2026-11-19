"""Inspection checklists as data (P-S11a): copied from the site library with its keys, and a
version row only when the content changed."""

import pytest

from core.tests.factories import LeagueFactory, TournamentFactory
from inspection.checklists import seed_checklist, seed_league_checklist

pytestmark = pytest.mark.django_db


def test_a_league_gets_its_own_copy_named_after_it(tournament):
    league = LeagueFactory(tournament=tournament, name="Soccer Infrared", abbrev="SIR")
    checklist = seed_league_checklist(league, "infrared")
    assert checklist.name == "Soccer Infrared checklist"
    assert checklist.tournament == tournament


def test_a_name_is_used_once_per_tournament(tournament):
    seed_checklist(tournament, "vision")
    with pytest.raises(ValueError, match="already has a checklist"):
        seed_checklist(tournament, "vision")
    # Another tournament may use the name.
    assert seed_checklist(TournamentFactory(), "vision").name == "Soccer Vision"
