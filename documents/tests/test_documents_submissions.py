"""The hand-in filter page and its prefill of the mail compose page."""

import datetime

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.submissions import filter_rows, submission_rows
from documents.tests.factories import (
    SubmissionFactory,
    document_of,
    key_of,
    seed_standard,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory()
    se = LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")
    ls = LeagueFactory(tournament=tournament, abbrev="LS", league_type="soccer")
    for league in (se, ls):
        seed_standard(league)
    alpha = TeamFactory(league=se, name="Alpha")
    beta = TeamFactory(league=se, name="Beta")
    gamma = TeamFactory(league=ls, name="Gamma")
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    return {
        "tournament": tournament,
        "se": se,
        "ls": ls,
        "teams": (alpha, beta, gamma),
        "user": user,
    }


_world = module_world(build)


@pytest.fixture
def world(client, _world):
    client.force_login(_world["user"])
    return _world


def _hand_in(team, template_key, *, late=False):
    config = document_of(team.league, template_key)
    return SubmissionFactory(
        team=team,
        document=config,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
        late=late,
    )


def _url(tournament):
    return reverse("documents:submissions", kwargs={"slug": tournament.slug})


def test_filters_and_chip_counts(world, client):
    alpha, _beta, _gamma = world["teams"]
    _hand_in(alpha, "poster")
    rows = submission_rows(world["tournament"], [world["se"], world["ls"]])
    base, shown = filter_rows(
        rows, leagues={world["se"].pk}, item="Poster (PDF upload)", status="missing"
    )
    assert [r.team.name for r in shown] == ["Beta"] and len(base) == 2
    base, _ = filter_rows(rows, required_only=True)
    assert {key_of(r.config) for r in base} == {"tdp"}
    _, shown = filter_rows(rows, query="gam")
    assert {r.team.name for r in shown} == {"Gamma"}
    page = client.get(
        _url(world["tournament"]), {"status": "missing", "item": "Poster (PDF upload)"}
    )
    html = page.content.decode()
    assert page.status_code == 200
    assert "Beta" in html and "Gamma" in html and "Alpha" not in html
    assert "2 of 9 rows" in html and "Missing 2" not in html
