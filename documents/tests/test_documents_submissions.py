"""P-M7: the hand-in filter page and its prefill of the mail compose page."""

import datetime
import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Submission
from documents.submissions import filter_rows, submission_rows
from documents.tests.factories import SITE_TYPE_NAMES, seed_standard

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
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
    client.force_login(user)
    return {"tournament": tournament, "se": se, "ls": ls, "teams": (alpha, beta, gamma)}


def _key(document):
    return next(k for k, name in SITE_TYPE_NAMES.items() if name == document.type.name)


def _hand_in(team, template_key, *, late=False):
    config = team.league.documents.get(type__name=SITE_TYPE_NAMES[template_key])
    return Submission.objects.create(
        portal=team.portal,
        document=config,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
        late=late,
    )


def _url(tournament):
    return reverse("documents:submissions", kwargs={"slug": tournament.slug})


def test_one_row_per_team_and_item_including_the_missing(world):
    alpha = world["teams"][0]
    _hand_in(alpha, "poster")
    _hand_in(alpha, "tdp", late=True)
    rows = submission_rows(world["tournament"])
    assert len(rows) == 3 * 4  # three teams, four items on
    by = {(r.team.name, _key(r.config)): r.status for r in rows}
    assert by[("Alpha", "poster")] == "submitted"
    assert by[("Alpha", "tdp")] == "late"
    assert by[("Beta", "poster")] == "missing"


def test_filters_and_chip_counts(world, client):
    alpha, _beta, _gamma = world["teams"]
    _hand_in(alpha, "poster")
    rows = submission_rows(world["tournament"])
    base, shown = filter_rows(rows, leagues={world["se"].pk}, item="Poster", status="missing")
    assert [r.team.name for r in shown] == ["Beta"] and len(base) == 2
    base, _ = filter_rows(rows, required_only=True)
    assert {_key(r.config) for r in base} == {"tdp", "poster"}
    _, shown = filter_rows(rows, query="gam")
    assert {r.team.name for r in shown} == {"Gamma"}
    page = client.get(_url(world["tournament"]), {"status": "missing", "item": "Poster"})
    html = page.content.decode()
    assert page.status_code == 200
    assert "Beta" in html and "Gamma" in html and "Alpha" not in html
    assert "Missing 2" in html and "Handed in 1" in html


def test_several_leagues_come_in_as_repeated_league_parameters(world, client):
    tournament, se, ls = world["tournament"], world["se"], world["ls"]
    third = LeagueFactory(tournament=tournament, abbrev="TH", league_type="soccer")
    seed_standard(third)
    TeamFactory(league=third, name="Delta")
    html = client.get(_url(tournament), {"league": [se.pk, ls.pk]}).content.decode()
    assert "Alpha" in html and "Gamma" in html and "Delta" not in html


def test_mail_the_selected_teams_prefills_compose_and_sends_nothing(world, client):
    alpha, beta, gamma = world["teams"]
    compose = reverse("tournament:mail_compose", kwargs={"slug": world["tournament"].slug})
    response = client.get(compose, {"teams": [beta.pk, gamma.pk]})
    teams = json.loads(response.context["rule_json"])["audience"]["sections"][0]["teams"]
    assert sorted(teams) == sorted([beta.pk, gamma.pk])
    assert alpha.pk not in teams
    from core.mail_models import OutboundEmail

    assert not OutboundEmail.objects.exists()
