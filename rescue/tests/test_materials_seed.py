"""P-M1 / P-M2 / P-M1': the standard hand-in items are rows, seeded by the button only; Add item offers the rest."""

import datetime

import pytest
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, MaterialsSeeded
from rescue.materials import (
    seed_item,
    use_standard_items,
    templates_not_yet_in,
)
from soccer.materials import KINDS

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


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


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


def _hub(tournament):
    return reverse("materials:hub", kwargs={"slug": tournament.slug})


def _use_url(tournament):
    return reverse("materials:use_standard", kwargs={"slug": tournament.slug})


def test_creating_a_soccer_league_creates_no_items(client, tournament):
    _login(client, tournament)
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    client.post(url, _LEAGUE_FORM, follow=True)
    league = League.objects.get(tournament=tournament, abbrev="SOC")
    assert not DocumentConfig.objects.filter(league=league).exists()
    assert not MaterialsSeeded.objects.filter(league=league).exists()


def test_the_button_seeds_the_four_rows_and_pressing_twice_adds_nothing(
    client, tournament, league
):
    _login(client, tournament)
    client.post(_use_url(tournament), {"league": league.pk})
    rows = DocumentConfig.objects.filter(league=league)
    assert set(rows.values_list("template_key", flat=True)) == set(KINDS)
    assert set(rows.values_list("kind", flat=True)) == {"item"}
    assert MaterialsSeeded.objects.filter(league=league).count() == 1
    client.post(_use_url(tournament), {"league": league.pk})
    assert rows.count() == len(KINDS)


def test_the_button_links_rows_of_the_same_template_across_leagues(client, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="SIR", league_type="soccer")
    _login(client, tournament)
    client.post(_use_url(tournament), {"league": league.pk})
    assert DocumentConfig.objects.get(league=league, template_key="poster").shared_key is None
    client.post(_use_url(tournament), {"league": other.pk})
    a = DocumentConfig.objects.get(league=league, template_key="poster")
    b = DocumentConfig.objects.get(league=other, template_key="poster")
    assert a.shared_key and a.shared_key == b.shared_key
    assert (
        DocumentConfig.objects.get(league=league, template_key="tdp").shared_key
        != a.shared_key
    )


def test_a_hub_visit_seeds_nothing_and_offers_the_button(client, tournament, league):
    _login(client, tournament)
    html = client.get(_hub(tournament)).content.decode()
    assert not DocumentConfig.objects.filter(league=league).exists()
    assert "Use the standard items" in html


def test_seeding_twice_gives_a_second_row_only_when_the_first_was_deleted(tournament, league):
    first, created = seed_item(league, "poster")
    again, created_again = seed_item(league, "poster")
    assert created and not created_again and first.pk == again.pk
    first.delete()
    third, created_third = seed_item(league, "poster")
    assert created_third and third.pk != first.pk


def test_a_custom_item_named_like_a_template_does_not_block_it(tournament, league):
    DocumentConfig.objects.create(
        league=league, tournament=tournament, kind="item", name="Poster", enabled=True
    )
    config, created = seed_item(league, "poster")
    assert created and config.name == "Poster (2)"


def test_templates_not_yet_in_lists_only_the_missing_ones(tournament, league):
    assert {t["key"] for t in templates_not_yet_in(league)} == set(KINDS)
    seed_item(league, "tdp")
    assert "tdp" not in {t["key"] for t in templates_not_yet_in(league)}


def test_rescue_leagues_are_not_seeded(tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RSC", league_type="rescue")
    assert use_standard_items(rescue) == 0
    assert not DocumentConfig.objects.filter(league=rescue).exists()


def test_add_item_from_a_template_and_blank_and_duplicate_names(client, tournament, league):
    _login(client, tournament)
    use_standard_items(league)
    DocumentConfig.objects.filter(league=league, template_key="video").delete()
    client.post(
        _hub(tournament),
        {"action": "add_item", "league": league.pk, "template": "video", "name": ""},
    )
    assert DocumentConfig.objects.filter(league=league, template_key="video").exists()
    client.post(
        _hub(tournament),
        {"action": "add_item", "league": league.pk, "template": "", "name": "Safety form"},
    )
    custom = DocumentConfig.objects.get(league=league, name="Safety form")
    assert custom.template_key == "" and custom.kind == "item"
    client.post(
        _hub(tournament),
        {"action": "add_item", "league": league.pk, "template": "", "name": "safety form"},
    )
    assert DocumentConfig.objects.filter(league=league, name__iexact="safety form").count() == 1


def test_delete_asks_first_and_names_the_hand_ins(client, tournament, league):
    _login(client, tournament)
    config, _ = seed_item(league, "poster")
    url = reverse(
        "materials:delete",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    html = client.get(url).content.decode()
    assert "alert-danger" in html and "Poster" in html
    assert DocumentConfig.objects.filter(pk=config.pk).exists()
    client.post(url)
    assert not DocumentConfig.objects.filter(pk=config.pk).exists()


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
    assert "Hand in your materials" in form.initial["subject"]
    from core.mail_texts import render_preview

    plain = render_preview(tournament, form.initial["subject"], form.initial["html_body"])["plain"]
    assert "the date the organizers gave you" in plain
    config.default_deadline = datetime.datetime(2027, 3, 29, 12, 0, tzinfo=datetime.UTC)
    config.deadline_zone = "aoe"
    config.save()
    plain = render_preview(tournament, form.initial["subject"], form.initial["html_body"])["plain"]
    assert "Mon 29 Mar 00:00 AoE" in plain
