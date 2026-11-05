"""#402 follow-up: the standard soccer materials are offered, never created by themselves."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig
from rescue.materials import materials_offer, set_up_materials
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


def _setup(league):
    return reverse(
        "materials:league_setup", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def test_creating_a_soccer_league_creates_no_materials_and_says_so(client, tournament):
    _login(client, tournament)
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    response = client.post(url, _LEAGUE_FORM, follow=True)
    league = League.objects.get(tournament=tournament, abbrev="SOC")
    assert not DocumentConfig.objects.filter(league=league).exists()
    html = response.content.decode()
    assert "not set up yet" in html
    assert "Set up the standard materials for SOC" in html


def test_the_league_page_lists_what_would_be_created(client, tournament, league):
    _login(client, tournament)
    html = client.get(_detail(league)).content.decode()
    for label in ("Team description paper", "Poster", "Short-form video", "Engineering journal"):
        assert label in html
    assert "worth 7 points in the award ranking" in html
    assert "reviewed but not scored" in html
    assert not DocumentConfig.objects.filter(league=league).exists()


def test_one_click_sets_up_everything_and_the_offer_goes_away(client, tournament, league):
    _login(client, tournament)
    response = client.post(_setup(league), {"kinds": list(KINDS)}, follow=True)
    assert response.redirect_chain[-1][0] == _detail(league)
    assert set(DocumentConfig.objects.filter(league=league).values_list("kind", flat=True)) == set(
        KINDS
    )
    assert "Set up the standard materials" not in client.get(_detail(league)).content.decode()
    assert LogEntry.objects.get_for_model(DocumentConfig).filter(
        action=LogEntry.Action.CREATE
    ).count() == len(KINDS)


def test_unticked_materials_are_not_created_and_no_selection_does_nothing(
    client, tournament, league
):
    _login(client, tournament)
    client.post(_setup(league), {"kinds": ["tdp", "poster"]})
    assert set(DocumentConfig.objects.filter(league=league).values_list("kind", flat=True)) == {
        "tdp",
        "poster",
    }
    assert [item["kind"] for item in materials_offer(league)] == ["video", "journal"]
    client.post(_setup(league), {"kinds": ["document", "nonsense"]})
    assert DocumentConfig.objects.filter(league=league).count() == 2


def test_existing_materials_are_untouched(client, tournament, league):
    set_up_materials(league, ["tdp"])
    config = DocumentConfig.objects.get(league=league, kind="tdp")
    config.requirement = "optional"
    config.save()
    _login(client, tournament)
    client.post(_setup(league), {"kinds": list(KINDS)})
    config.refresh_from_db()
    assert config.requirement == "optional"
    assert DocumentConfig.objects.filter(league=league).count() == len(KINDS)


def test_only_those_who_configure_materials_get_the_offer(client, tournament, league):
    for role in ("soccer.reviewer", "soccer.scorekeeper", "rescue.committee"):
        _login(client, tournament, role)
        html = client.get(_detail(league)).content.decode()
        assert "Set up the standard materials" not in html, role
        assert client.post(_setup(league), {"kinds": ["tdp"]}).status_code == 403, role
    _login(client, tournament, "soccer.committee")
    assert "Set up the standard materials" in client.get(_detail(league)).content.decode()
    assert client.post(_setup(league), {"kinds": ["tdp"]}).status_code == 302
    assert DocumentConfig.objects.filter(league=league, kind="tdp").exists()


def test_rescue_leagues_get_no_offer_and_no_setup(client, tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    _login(client, tournament)
    assert materials_offer(rescue) == []
    assert "Set up the standard materials" not in client.get(_detail(rescue)).content.decode()
    assert client.post(_setup(rescue), {"kinds": ["tdp"]}).status_code == 404
    assert not DocumentConfig.objects.filter(league=rescue).exists()


def test_archived_tournament_offers_nothing_and_refuses(client, tournament, league):
    _login(client, tournament)
    tournament.is_archived = True
    tournament.save()
    assert "Set up the standard materials" not in client.get(_detail(league)).content.decode()
    assert client.post(_setup(league), {"kinds": ["tdp"]}).status_code == 423
    assert not DocumentConfig.objects.filter(league=league).exists()


def test_an_archive_after_dispatch_is_refused_on_the_locked_row(
    client, tournament, league, monkeypatch
):
    from core.archive import TournamentArchived

    _login(client, tournament)

    def refuse(*args, **kwargs):
        raise TournamentArchived(tournament)

    monkeypatch.setattr("rescue.materials.lock_tournament", refuse)
    assert client.post(_setup(league), {"kinds": ["tdp"]}).status_code == 423
    assert not DocumentConfig.objects.filter(league=league).exists()


def test_the_hub_lists_each_leagues_offer_and_can_set_one_up(client, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="TWO", league_type="soccer")
    _login(client, tournament)
    hub = reverse("materials:hub", kwargs={"slug": tournament.slug})
    html = client.get(hub).content.decode()
    assert "Set up the standard materials for SOC" in html
    assert "Set up the standard materials for TWO" in html
    assert "for all 2 leagues" in html
    assert not DocumentConfig.objects.exists()
    response = client.post(_setup(league), {"kinds": list(KINDS), "next": "hub"})
    assert response["Location"] == hub
    assert DocumentConfig.objects.filter(league=league).count() == len(KINDS)
    assert not DocumentConfig.objects.filter(league=other).exists()
    client.post(hub)
    assert DocumentConfig.objects.filter(league=other).count() == len(KINDS)


def test_the_hub_form_sets_up_every_league_that_was_filled_in(client, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="TWO", league_type="soccer")
    _login(client, tournament)
    hub = reverse("materials:hub", kwargs={"slug": tournament.slug})
    html = client.get(hub).content.decode()
    assert html.count("<form") == html.count("</form>")
    assert f'name="kinds_{league.pk}"' in html and f'name="kinds_{other.pk}"' in html
    client.post(
        hub,
        {
            "action": "offers",
            f"kinds_{league.pk}": ["tdp", "poster"],
            f"kinds_{other.pk}": ["video"],
            f"deadline_{other.pk}": "2027-03-30T12:00",
            "deadline": "2027-03-29T12:00",
        },
    )
    assert set(DocumentConfig.objects.filter(league=league).values_list("kind", flat=True)) == {
        "tdp",
        "poster",
    }
    assert set(DocumentConfig.objects.filter(league=other).values_list("kind", flat=True)) == {
        "video"
    }
    assert DocumentConfig.objects.get(league=league, kind="tdp").default_deadline.day == 29
    assert DocumentConfig.objects.get(league=other, kind="video").default_deadline.day == 30


def test_the_default_hand_in_mail_names_the_deadline_only_when_one_is_set(
    client, tournament, league
):
    _login(client, tournament)
    mail = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    set_up_materials(league, ["tdp"])
    html = client.get(mail, {"handin": league.pk}).content.decode()
    assert "Please submit by" not in html and "Hand in your materials" in html
    config = DocumentConfig.objects.get(league=league, kind="tdp")
    config.default_deadline = datetime.datetime(2027, 3, 29, 12, 0, tzinfo=datetime.UTC)
    config.save()
    html = client.get(mail, {"handin": league.pk}).content.decode()
    assert "Please submit by" in html and "29 March 2027" in html
