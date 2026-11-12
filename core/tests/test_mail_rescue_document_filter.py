"""Mail hand-in filtering includes enabled Rescue documents, without extending portal items."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core import audience
from core.mail_recipients import evaluate, handin_item_names
from core.tests.factories import LeagueFactory, TeamFactory
from rescue.documents import DocumentConfig, get_or_create_document_config, items_for_team
from rescue.materials import seed_item
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import RescueTeamDocumentFactory, RescueTeamProfileFactory
from soccer.materials import blocks_for
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("case", ["missing", "submitted", "legacy_answers", "disabled"])
def test_rescue_handin_status_filter_uses_its_enabled_document(tournament, case):
    league = LeagueFactory(tournament=tournament, league_type="rescue")
    team = TeamFactory(league=league)
    config = get_or_create_document_config(league)
    config.enabled = case != "disabled"
    config.save()
    if case in ("submitted", "legacy_answers"):
        RescueTeamDocumentFactory(
            profile=RescueTeamProfileFactory(team=team),
            config=config,
            submitted_at=timezone.now() if case == "submitted" else None,
            answers={"answer": "Existing hand-in"},
        )
    rule = {"audience": audience.from_values([f"t:{team.pk}"], tournament)}
    missing = evaluate({**rule, "handin": "missing"}, tournament=tournament)
    complete = evaluate({**rule, "handin": "complete"}, tournament=tournament)
    assert {hit.team.pk for hit in missing.teams} == ({team.pk} if case == "missing" else set())
    assert {hit.team.pk for hit in complete.teams} == (set() if case == "missing" else {team.pk})
    assert list(items_for_team(team, on=True)) == []


def test_rescue_document_is_offered_and_an_explicit_other_item_does_not_select_it(
    client, tournament
):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue")
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=rescue)
    config = get_or_create_document_config(rescue)
    config.enabled = True
    config.save()
    poster, _ = seed_item(soccer, "poster")
    assert config.name in handin_item_names(tournament)
    rule = {"audience": audience.from_values([f"t:{team.pk}"], tournament), "handin": "missing"}
    assert not evaluate({**rule, "items": [poster.name]}, tournament=tournament).teams
    assert [
        hit.team.pk
        for hit in evaluate({**rule, "items": [config.name]}, tournament=tournament).teams
    ] == [team.pk]
    # Preserve the actual existing Everyone portal and form access in the mail filter too.
    wider = DocumentConfig.objects.create(
        tournament=tournament, kind="item", name="Everyone form", enabled=True
    )
    profile = get_or_create_team_profile(team)
    portal = reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": profile.access_token},
    )
    assert "Everyone form" in client.get(portal).content.decode()
    form = reverse(
        "materials:team_material",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
            "item": wider.pk,
        },
    )
    assert client.get(form).status_code == 200
    assert set(evaluate(rule, tournament=tournament).teams[0].missing) == {config.name, wider.name}
    assert evaluate({**rule, "items": [wider.name]}, tournament=tournament).teams[0].missing == [
        wider.name
    ]
    client.force_login(make_caller("host", tournament))
    response = client.get(
        reverse("tournament:mail_compose", kwargs={"slug": tournament.slug}),
        {"purpose": "handin_reminder", "league": rescue.pk},
    )
    initial = response.context["rule_json"]
    import json

    assert [hit.team.pk for hit in evaluate(json.loads(initial), tournament=tournament).teams] == [
        team.pk
    ]


@pytest.mark.parametrize("scope", ["everyone", "rescue", "league", "soccer"])
@pytest.mark.parametrize("state", ["missing", "submitted", "disabled"])
def test_rescue_wider_item_portal_and_form_access_match_mail_state(
    client, tournament, scope, state
):
    league = LeagueFactory(tournament=tournament, league_type="rescue")
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)
    document = get_or_create_document_config(league)
    document.enabled = True
    document.save()
    RescueTeamDocumentFactory(profile=profile, config=document, submitted_at=timezone.now())
    wider = DocumentConfig.objects.create(
        tournament=tournament,
        league=league if scope == "league" else None,
        sport=scope if scope in ("rescue", "soccer") else "",
        kind="item",
        name=f"Visible {scope} item",
        enabled=state != "disabled",
        hand_in="link",
        blocks=blocks_for("", "link", f"Visible {scope} item"),
    )
    form = reverse(
        "materials:team_material",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
            "item": wider.pk,
        },
    )
    visible = scope != "soccer" and state != "disabled"
    response = client.get(form)
    assert response.status_code == (200 if visible else 404)
    portal = reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": profile.access_token},
    )
    assert (wider.name in client.get(portal).content.decode()) is visible
    if visible and state == "submitted":
        assert client.post(form, {"link": "https://example.test/handin"}).status_code == 302
    rule = {"audience": audience.from_values([f"t:{team.pk}"], tournament)}
    missing = evaluate({**rule, "handin": "missing"}, tournament=tournament)
    complete = evaluate({**rule, "handin": "complete"}, tournament=tournament)
    expected_missing = visible and state == "missing"
    assert [hit.team.pk for hit in missing.teams] == ([team.pk] if expected_missing else [])
    assert [hit.team.pk for hit in complete.teams] == ([] if expected_missing else [team.pk])
    if expected_missing:
        assert missing.teams[0].missing == [wider.name]
        assert wider.name in handin_item_names(tournament)
    # Item-name selection ignores the already submitted document and unrelated wider items.
    selected = evaluate(
        {**rule, "handin": "missing", "items": [document.name]}, tournament=tournament
    )
    assert selected.teams == []
