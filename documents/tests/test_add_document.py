"""P-M1 / P-M2 / P-M1': the standard hand-in items are rows, seeded by the button only; Add item offers the rest."""

import datetime

import pytest
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.tests.factories import TeamFactory, UserFactory
from documents.models import Document
from documents.tests.factories import SITE_TYPE_NAMES, seed_item, seed_standard, tournament_type

pytestmark = pytest.mark.django_db

_LEAGUE_FORM = {
    "name": "Soccer Open",
    "abbrev": "SOC",
    "league_type": "soccer",
    "points_win": 3,
    "points_draw": 1,
    "points_loss": 0,
    "bye_home_goals": 10,
}


def _login(client, tournament, role=None):
    user = UserFactory()
    if role:
        StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    else:
        TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _detail(league):
    return reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_creating_a_soccer_league_creates_no_items(client, tournament):
    _login(client, tournament)
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    client.post(url, _LEAGUE_FORM, follow=True)
    league = League.objects.get(tournament=tournament, abbrev="SOC")
    assert not Document.objects.filter(league=league).exists()


def test_seeding_twice_gives_a_second_row_only_when_the_first_was_deleted(tournament, league):
    first, created = seed_item(league, "poster")
    again, created_again = seed_item(league, "poster")
    assert created and not created_again and first.pk == again.pk
    first.delete()
    third, created_third = seed_item(league, "poster")
    assert created_third and third.pk != first.pk


def test_add_document_offers_the_tournament_types_not_the_site_library(tournament, league):
    from documents.tests.factories import tournament_type
    from documents.types import types_for_league

    assert not types_for_league(tournament, league).exists()
    tournament_type(tournament, "tdp")
    tournament_type(tournament, "community_award")
    assert [t.name for t in types_for_league(tournament, league)] == [
        "Community award vote",
        "Team description paper",
    ]


def test_a_template_adds_again_without_a_name_and_lands_on_the_new_document(
    client, tournament, league, hub_url
):
    _login(client, tournament)
    template = tournament_type(tournament, "tdp")
    post = {"action": "add_item", "league": league.pk, "type": template.pk, "name": "  "}
    responses = [client.post(hub_url, post) for _ in range(3)]
    assert list(
        Document.objects.filter(league=league).order_by("pk").values_list("name", flat=True)
    ) == ["Team description paper", "Team description paper (2)", "Team description paper (3)"]
    last = Document.objects.get(league=league, name="Team description paper (3)")
    assert responses[-1]["Location"] == reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": last.pk},
    )
    assert last.type_id == template.pk and last.review_blocks.exists()
    # A name the host typed that is taken is still refused.
    client.post(hub_url, {**post, "name": "team description paper"})
    assert Document.objects.filter(league=league).count() == 3


def test_add_item_from_a_template_and_blank_and_duplicate_names(
    client, tournament, league, hub_url
):
    _login(client, tournament)
    seed_standard(league, together=True)
    Document.objects.filter(league=league, type__name=SITE_TYPE_NAMES["video"]).delete()
    client.post(
        hub_url,
        {
            "action": "add_item",
            "league": league.pk,
            "type": tournament_type(tournament, "video").pk,
            "name": "",
        },
    )
    assert Document.objects.filter(league=league, type__name=SITE_TYPE_NAMES["video"]).exists()
    client.post(
        hub_url,
        {"action": "add_item", "league": league.pk, "type": "", "name": "Safety form"},
    )
    custom = Document.objects.get(league=league, name="Safety form")
    assert custom.type_id is None
    client.post(
        hub_url,
        {"action": "add_item", "league": league.pk, "type": "", "name": "safety form"},
    )
    assert Document.objects.filter(league=league, name__iexact="safety form").count() == 1


def test_delete_asks_first_and_names_the_hand_ins(client, tournament, league):
    _login(client, tournament)
    config, _ = seed_item(league, "poster")
    url = reverse(
        "documents:delete",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    html = client.get(url).content.decode()
    assert "alert-danger" in html and "Poster" in html
    assert Document.objects.filter(pk=config.pk).exists()
    client.post(url)
    assert not Document.objects.filter(pk=config.pk).exists()


def test_the_hand_in_mail_opens_the_saved_text_and_names_the_deadline_zone(
    client, tournament, league
):
    _login(client, tournament)
    team = TeamFactory(league=league)
    mail = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    config, _ = seed_item(league, "tdp")
    response = client.get(mail, {"purpose": "handin_link", "league": league.pk})
    form = response.context["form"]
    assert form.initial["teams"] == [team.pk] and form.initial["purpose"] == "handin_link"
    assert "Hand in your documents" in form.initial["subject"]
    from core.mail_texts import render_preview

    plain = render_preview(tournament, form.initial["subject"], form.initial["html_body"])["plain"]
    assert "the date the organizers gave you" in plain
    config.default_deadline = datetime.datetime(2027, 3, 29, 12, 0, tzinfo=datetime.UTC)
    config.deadline_zone = "aoe"
    config.save()
    plain = render_preview(tournament, form.initial["subject"], form.initial["html_body"])["plain"]
    assert "Mon 29 Mar 00:00 AoE" in plain
