"""P-M3: items for everyone and for all soccer teams (an item with no league), the one resolver
``items_for_team``, and the scope control on an item's settings page."""

import json

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, TeamDocument, items_for_team
from rescue.materials import (
    create_wide_item,
    ensure_material,
    materials_todo,
    missing_items_by_team,
)
from rescue.portal import get_or_create_team_profile
from rescue.submissions import submission_rows

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def se(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")


@pytest.fixture
def sl(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SL", league_type="soccer")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _portal_home(client, team):
    token = get_or_create_team_profile(team).access_token
    return client.get(
        reverse(
            "materials:team_portal_home",
            kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token},
        )
    )


def test_the_resolver_gives_a_team_its_league_its_sport_and_everyone(
    tournament, se, sl, rescue_league
):
    own, _ = ensure_material(se, "poster")
    other, _ = ensure_material(sl, "poster")
    everyone = create_wide_item(tournament, "Code of conduct")
    soccer = create_wide_item(tournament, "Venue rules", "soccer")
    team = TeamFactory(league=se)
    rescue_team = TeamFactory(league=rescue_league)
    assert set(items_for_team(team)) == {own, everyone, soccer}
    assert other not in items_for_team(team)
    # Rescue's team gets the one for everyone, never the soccer one or a soccer league's rows.
    assert set(items_for_team(rescue_team)) == {everyone}


def test_the_resolver_ignores_another_tournaments_items(tournament, se):
    create_wide_item(TournamentFactory(), "Elsewhere")
    assert not items_for_team(TeamFactory(league=se)).exists()


def test_an_off_item_is_not_on(tournament, se):
    item = create_wide_item(tournament, "Code of conduct")
    team = TeamFactory(league=se)
    assert list(items_for_team(team, on=True)) == [item]
    item.requirement = "off"
    item.enabled = False
    item.save()
    assert not items_for_team(team, on=True).exists()


def test_a_tournament_wide_item_shows_on_every_soccer_portal(client, tournament, se, sl):
    create_wide_item(tournament, "Code of conduct")
    for league in (se, sl):
        html = _portal_home(client, TeamFactory(league=league)).content.decode()
        assert "Code of conduct" in html


def test_a_team_hands_a_wide_item_in(client, tournament, se):
    item = create_wide_item(tournament, "Code of conduct")
    team = TeamFactory(league=se)
    token = get_or_create_team_profile(team).access_token
    url = reverse(
        "materials:team_material",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token, "item": item.pk},
    )
    assert client.get(url).status_code == 200
    key = item.blocks[0]["questions"][0]["question_id"]
    assert client.post(url, {key: "Agreed"}).status_code == 302
    document = TeamDocument.objects.get(config=item, profile__team=team)
    assert document.submitted_at is not None


def test_a_wide_item_is_not_reachable_by_a_team_of_another_sport(client, tournament, se):
    item = create_wide_item(tournament, "Soccer only", "soccer")
    rescue_team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    token = get_or_create_team_profile(rescue_team).access_token
    url = reverse(
        "materials:team_material",
        kwargs={
            "slug": tournament.slug,
            "team_pk": rescue_team.pk,
            "token": token,
            "item": item.pk,
        },
    )
    assert client.get(url).status_code == 404


def test_a_required_wide_item_is_on_the_to_do_for_every_soccer_team(tournament, se, sl):
    item = create_wide_item(tournament, "Code of conduct")
    item.requirement = "required"
    item.save()
    teams = [TeamFactory(league=se), TeamFactory(league=sl)]
    entries = [i for group in materials_todo(tournament) for i in group["items"]]
    assert {(e["team"].pk, e["config"].pk) for e in entries} == {(t.pk, item.pk) for t in teams}
    assert {e["league"].pk for e in entries} == {se.pk, sl.pk}


def test_hand_in_filter_and_missing_items_read_wide_items(tournament, se, sl):
    item = create_wide_item(tournament, "Code of conduct", "soccer")
    teams = [TeamFactory(league=se), TeamFactory(league=sl)]
    rows = submission_rows(tournament)
    assert {(r.team.pk, r.config.pk, r.status) for r in rows} == {
        (t.pk, item.pk, "missing") for t in teams
    }
    assert missing_items_by_team(tournament) == {t.pk: ["Code of conduct"] for t in teams}


def test_a_team_that_handed_a_wide_item_in_is_no_longer_missing_it(tournament, se):
    from django.utils import timezone

    item = create_wide_item(tournament, "Code of conduct")
    team = TeamFactory(league=se)
    TeamDocument.objects.create(
        profile=get_or_create_team_profile(team), config=item, submitted_at=timezone.now()
    )
    assert missing_items_by_team(tournament) == {team.pk: []}


def test_the_hub_has_the_two_wide_groups_above_the_leagues(client, tournament, se, host):
    item = create_wide_item(tournament, "Code of conduct")
    html = client.get(reverse("materials:hub", kwargs={"slug": tournament.slug})).content.decode()
    marks = ("league-everyone", "league-soccer", f"league-{se.pk}")
    everyone, soccer, league = (html.index(f'id="{m}"') for m in marks)
    assert everyone < soccer < league
    assert "Code of conduct" in html
    url = reverse("materials:config_wide", kwargs={"slug": tournament.slug, "pk": item.pk})
    assert url in html


def _data(config, **extra):
    data = {
        "name": config.name,
        "description": "",
        "requirement": "optional",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "0",
        "scoring_bonus_points": "0",
    }
    return data | extra


def _scope_choices(client, league, config):
    page = client.get(
        reverse(
            "materials:config",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
        )
    )
    return [value for value, _label in page.context["form"].fields["scope"].choices]


def test_a_scored_item_is_not_offered_a_wider_scope(client, se, host):
    config, _ = ensure_material(se, "poster")
    choices = _scope_choices(client, se, config)
    assert choices == [f"league:{se.pk}", "together"]


def test_a_reviewed_unscored_item_is_not_offered_a_wider_scope(client, se, host):
    journal, _ = ensure_material(se, "journal")  # unscored, but it has a rubric
    assert journal.is_unscored and journal.review_blocks.exists()
    assert "everyone" not in _scope_choices(client, se, journal)


def test_nothing_refuses_a_scored_item_it_just_is_not_offered(client, tournament, se, host):
    config, _ = ensure_material(se, "poster")
    response = client.post(
        reverse(
            "materials:config",
            kwargs={"slug": tournament.slug, "abbrev": se.abbrev, "pk": config.pk},
        ),
        _data(config, scope="everyone", scoring_max_points="5"),
    )
    # A forged scope is not one of the offered choices: the form says so, and nothing moves.
    assert response.status_code == 400
    config.refresh_from_db()
    assert config.league_id == se.pk


def test_an_unscored_item_moves_to_everyone_and_the_hub_lists_it_there(
    client, tournament, se, sl, host
):
    from rescue.materials import create_blank_item

    config = create_blank_item(se, "Safety declaration")
    assert "everyone" in _scope_choices(client, se, config)
    response = client.post(
        reverse(
            "materials:config",
            kwargs={"slug": tournament.slug, "abbrev": se.abbrev, "pk": config.pk},
        ),
        _data(config, scope="everyone", unscored="on"),
    )
    config.refresh_from_db()
    assert config.league_id is None and config.sport == ""
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "materials:config_wide", kwargs={"slug": tournament.slug, "pk": config.pk}
    )
    assert items_for_team(TeamFactory(league=sl)).filter(pk=config.pk).exists()


def test_a_wide_item_goes_back_to_one_league(client, tournament, se, sl, host):
    item = create_wide_item(tournament, "Safety declaration", "soccer")
    url = reverse("materials:config_wide", kwargs={"slug": tournament.slug, "pk": item.pk})
    choices = [v for v, _ in client.get(url).context["form"].fields["scope"].choices]
    assert choices == ["everyone", "soccer", f"league:{se.pk}", f"league:{sl.pk}"]
    response = client.post(url, _data(item, scope=f"league:{sl.pk}", unscored="on"))
    item.refresh_from_db()
    assert item.league_id == sl.pk and item.sport == ""
    assert response["Location"] == reverse(
        "materials:config",
        kwargs={"slug": tournament.slug, "abbrev": "SL", "pk": item.pk},
    )


def test_moving_to_a_scope_that_has_the_name_is_refused(client, tournament, se, host):
    from rescue.materials import create_blank_item

    create_wide_item(tournament, "Safety declaration")
    config = create_blank_item(se, "Safety declaration")
    response = client.post(
        reverse(
            "materials:config",
            kwargs={"slug": tournament.slug, "abbrev": se.abbrev, "pk": config.pk},
        ),
        _data(config, scope="everyone", unscored="on"),
    )
    assert response.status_code == 400
    config.refresh_from_db()
    assert config.league_id == se.pk


def test_the_wide_settings_page_has_no_review_links_and_deletes(client, tournament, se, host):
    item = create_wide_item(tournament, "Code of conduct")
    page = client.get(
        reverse("materials:config_wide", kwargs={"slug": tournament.slug, "pk": item.pk})
    )
    assert page.status_code == 200
    assert b"Review queue" not in page.content
    delete = reverse("materials:delete_wide", kwargs={"slug": tournament.slug, "pk": item.pk})
    assert client.get(delete).status_code == 200
    assert client.post(delete).status_code == 302
    assert not DocumentConfig.objects.filter(pk=item.pk).exists()


def test_a_wide_item_url_never_opens_a_league_row(client, tournament, se, host):
    config, _ = ensure_material(se, "poster")
    response = client.get(
        reverse("materials:config_wide", kwargs={"slug": tournament.slug, "pk": config.pk})
    )
    assert response.status_code == 404
