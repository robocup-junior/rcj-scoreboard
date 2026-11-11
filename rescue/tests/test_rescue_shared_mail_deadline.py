"""The shared hand-in saved text includes an enabled Rescue document's real deadline."""

import datetime as dt

import pytest
from django.urls import reverse

from core.mail_texts import render_preview
from core.mail_views import _build_variables
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.documents import DocumentConfig, get_or_create_document_config
from rescue.materials import seed_item
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

DEADLINE = dt.datetime(2027, 3, 29, 12, tzinfo=dt.UTC)
FALLBACK = "the date the organizers gave you"


@pytest.mark.parametrize(
    "case",
    [
        "rescue_active",
        "soccer_active",
        "rescue_disabled",
        "rescue_no_deadline",
        "rescue_wide",
        "rescue_off",
    ],
)
def test_shared_deadline_variable_and_saved_text_cover_rescue_document(client, case):
    tournament = TournamentFactory(timezone="Europe/Berlin")
    league = LeagueFactory(
        tournament=tournament, league_type="soccer" if case == "soccer_active" else "rescue"
    )
    team = TeamFactory(league=league)
    team.contacts.create(email="mentor@example.test", kind="mentor")
    if case == "soccer_active":
        config, _ = seed_item(league, "tdp")
    else:
        config = get_or_create_document_config(league)
    config.enabled = case != "rescue_disabled"
    if case == "rescue_off":
        config.requirement = DocumentConfig.Requirement.OFF
    config.default_deadline = None if case == "rescue_no_deadline" else DEADLINE
    config.deadline_zone = "aoe"
    config.save()
    if case == "rescue_wide":
        DocumentConfig.objects.create(
            tournament=tournament,
            kind=DocumentConfig.Kind.ITEM,
            name="Everyone item",
            enabled=True,
            scoring={"unscored": True},
            default_deadline=DEADLINE - dt.timedelta(days=1),
            deadline_zone="aoe",
        )
    before = type(config).objects.filter(pk=config.pk).values().get()
    client.force_login(make_caller("host", tournament))
    url = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    response = client.get(url, {"purpose": "handin_link", "league": league.pk})
    assert response.status_code == 200
    initial = response.context["form"].initial
    assert initial["purpose"] == "handin_link" and "${deadline}" in initial["html_body"]
    variables = _build_variables(team, tournament)
    preview = render_preview(tournament, initial["subject"], initial["html_body"], team=team)
    expected = "Mon 29 Mar 00:00 AoE" if case in ("rescue_active", "soccer_active") else FALLBACK
    if case == "rescue_wide":
        expected = "Sun 28 Mar 00:00 AoE"
    assert expected in preview["plain"], (
        f"case={case}; deadline variable={variables['deadline']!r}; actual saved-text preview={preview['plain']!r}"
    )
    assert variables["deadline"] == expected
    assert type(config).objects.filter(pk=config.pk).values().get() == before
