"""#402 PR3: documents and reviews are audit-logged; portal writes carry via_portal."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.activity import who_label
from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import RescueDocumentReviewer, RescueTeamDocument, sync_reviewer_rows
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import RescueDocumentConfigFactory

pytestmark = pytest.mark.django_db

QUESTION = {"question_id": "q_text", "type": "input", "title": "About", "required": False}
BLOCKS = [{"block_id": "b1", "title": "General", "questions": [QUESTION]}]
LONG = "x" * 400


def _entries(model, action=None):
    qs = LogEntry.objects.filter(content_type__model=model._meta.model_name)
    return qs.filter(action=action) if action is not None else qs


@pytest.fixture
def team():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="rescue")
    RescueDocumentConfigFactory(league=league, blocks=BLOCKS)
    return TeamFactory(league=league)


def test_portal_save_is_logged_as_the_team_portal_with_the_full_old_text(client, team):
    profile = get_or_create_team_profile(team)
    url = reverse(
        "rescue:team_document",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
        },
    )
    assert client.post(url, {"q_text": "first " + LONG}).status_code == 302
    assert client.post(url, {"q_text": "second"}).status_code == 302
    document = RescueTeamDocument.objects.get(profile=profile)
    updates = list(_entries(RescueTeamDocument, LogEntry.Action.UPDATE).order_by("pk"))
    assert len(updates) == 2
    for entry in updates:
        assert entry.additional_data["via_portal"] == {"team": team.pk, "name": team.name}
        assert entry.additional_data["source"] == "portal"
        assert who_label(entry) == f"Team portal ({team.name})"
    # The second change keeps the old full text, not a cut-off copy.
    assert "first " + LONG in updates[1].changes_dict["answers"][0]
    assert document.answers


def test_activity_page_folds_long_values(client, team):
    from core.models import TournamentMembership

    profile = get_or_create_team_profile(team)
    url = reverse(
        "rescue:team_document",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
        },
    )
    client.post(url, {"q_text": "first " + LONG})
    client.post(url, {"q_text": "second"})
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=team.league.tournament, role="host")
    client.force_login(host)
    page = client.get(
        reverse("tournament:activity", kwargs={"slug": team.league.tournament.slug})
    ).content.decode()
    assert "long-change" in page
    assert "first " + LONG in page  # full text is there, inside the <details>
    assert page.index("long-change") < page.index("first " + LONG)


def test_reviewer_sync_is_logged():
    tournament = TournamentFactory()
    LeagueFactory(tournament=tournament, league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.reviewer")
    sync_reviewer_rows(tournament)
    sync_reviewer_rows(tournament)  # idempotent: no second entry
    assert RescueDocumentReviewer.objects.filter(user=user).count() == 1
    assert _entries(RescueDocumentReviewer, LogEntry.Action.CREATE).count() == 1
