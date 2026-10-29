"""#402: one reviewer role per sport, each mirrored into its own sport's leagues."""

import pytest
from django.urls import reverse

from core.models import League, StaffGrant
from core.roles import Cap
from core.scopes import can, staff_snapshot
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from rescue.documents import RescueDocumentReviewer, sync_reviewer_rows

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    rescue = LeagueFactory(tournament=tournament, abbrev="RES", league_type=League.Type.RESCUE)
    return tournament, soccer, rescue


def test_soccer_reviewer_grant_covers_only_soccer_leagues(world):
    tournament, soccer, rescue = world
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.reviewer")
    sync_reviewer_rows(tournament)
    assert set(
        RescueDocumentReviewer.objects.filter(user=user).values_list("league", flat=True)
    ) == {soccer.pk}
    assert can(user, tournament, Cap.DOCS_REVIEW, league=soccer)
    assert not can(user, tournament, Cap.DOCS_REVIEW, league=rescue)
    assert not can(user, tournament, Cap.DOCS_CONFIGURE, league=soccer)
    snapshot = staff_snapshot(user, tournament)
    assert Cap.DOCS_REVIEW in snapshot.caps(sport="soccer")
    assert Cap.DOCS_REVIEW not in snapshot.caps(sport="rescue")
    assert snapshot.role_labels() == ["Materials reviewer"]


def test_rescue_reviewer_grant_does_not_reach_soccer(world):
    tournament, soccer, rescue = world
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.reviewer")
    sync_reviewer_rows(tournament)
    assert not RescueDocumentReviewer.objects.filter(user=user, league=soccer).exists()
    assert can(user, tournament, Cap.DOCS_REVIEW, league=rescue)
    assert not can(user, tournament, Cap.DOCS_REVIEW, league=soccer)


def test_revoking_one_sport_keeps_the_other(world):
    tournament, _soccer, rescue = world
    user = UserFactory()
    for role in ("soccer.reviewer", "rescue.reviewer"):
        StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    sync_reviewer_rows(tournament)
    grant = StaffGrant.objects.get(user=user, role="soccer.reviewer")
    grant.delete()
    sync_reviewer_rows(tournament, revoked=grant)
    assert set(
        RescueDocumentReviewer.objects.filter(user=user).values_list("league", flat=True)
    ) == {rescue.pk}


def test_new_soccer_league_gets_reviewer_rows(client, world):
    tournament, _soccer, _rescue = world
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="soccer.reviewer")
    sync_reviewer_rows(tournament)
    from tests.helpers import make_caller

    host = make_caller("host", tournament)
    client.force_login(host)
    response = client.post(
        reverse("tournament:league_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Open",
            "abbrev": "OPN",
            "league_type": "soccer",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "bye_home_goals": 10,
        },
    )
    assert response.status_code == 302, response.content[:500]
    created = League.objects.get(tournament=tournament, abbrev="OPN")
    assert RescueDocumentReviewer.objects.filter(user=reviewer, league=created).exists()
