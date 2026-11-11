"""Portal cards respect an unsubmitted team's deadline override while remaining Missing."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.deadlines import deadline_text
from rescue.documents import TeamDocument
from rescue.materials import seed_item
from rescue.portal import get_or_create_team_profile
from rescue.templatetags.document_tags import team_materials

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "case", ["closed_override", "extended_override", "default", "submitted_control"]
)
def test_portal_card_uses_effective_team_deadline_before_first_handin(client, case):
    tournament = TournamentFactory(timezone="UTC")
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    config, _ = seed_item(team.league, "video")
    now = timezone.now()
    past, future = now - dt.timedelta(days=1), now + dt.timedelta(days=5)
    config.default_deadline = past if case in ("extended_override", "submitted_control") else future
    config.late_policy = "closed"
    config.save()
    override = past if case == "closed_override" else (None if case == "default" else future)
    profile = get_or_create_team_profile(team)
    document = TeamDocument.objects.create(
        profile=profile,
        config=config,
        deadline=override,
        submitted_at=now if case == "submitted_control" else None,
    )
    row = next(
        row for row in team_materials(team, profile.access_token) if row["config"].pk == config.pk
    )
    home = reverse(
        "materials:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": profile.access_token},
    )
    page = client.get(home)
    assert page.status_code == 200
    submit = row["url"]
    form = client.get(submit)
    assert form.status_code == 200
    assert form.context["editable"] == (case != "closed_override")
    expected = override or config.default_deadline
    assert row["deadline"] == expected
    assert row["state"] == ("submitted" if case == "submitted_control" else "missing")
    assert row["closed"] == (case == "closed_override")
    assert deadline_text(expected, config.deadline_zone, tournament).encode() in page.content
    if case != "submitted_control":
        assert b"Missing" in page.content and b"Replace" not in page.content
        document.refresh_from_db()
        assert document.submitted_at is None
