"""The Templates tab and the site library: card order, delete from the row, the filter bars."""

import re

import pytest
from django.urls import reverse

from core.models import StaffGrant, UserPreference
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import DocumentType
from documents.tests.factories import tournament_type
from documents.types import add_document

pytestmark = pytest.mark.django_db

SITE = reverse("documents:types")


def _url(tournament):
    return reverse("documents:tournament_types", kwargs={"slug": tournament.slug})


def _make(tournament, name, audience=""):
    return DocumentType.objects.create(tournament=tournament, name=name, audience=audience)


def _site(name, audience=""):
    return DocumentType.objects.create(tournament=None, name=name, audience=audience)


def _superuser(client):
    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    return admin


def _delete(client, tournament, doc_type):
    return client.post(_url(tournament), {"action": "delete", "type": doc_type.pk}, follow=True)


def _rescue_committee(client, tournament):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)


# --- order -------------------------------------------------------------------------------------


def test_the_templates_page_lists_new_template_then_the_tournaments_then_the_library(
    client, tournament, host
):
    _site("Site one")
    _make(tournament, "Ours")
    html = client.get(_url(tournament)).content.decode()
    titles = [
        html.index(t)
        for t in (
            ">New template<",
            'aria-label="Document templates"',
            'aria-label="Template library"',
        )
    ]
    assert titles == sorted(titles)
    assert html.index("fbar") < html.index('aria-label="Document templates"')


# --- delete (tournament) -------------------------------------------------------------------------


def test_an_unused_template_is_deleted_from_its_row(client, tournament, host):
    spare = _make(tournament, "Spare form")
    html = client.get(_url(tournament)).content.decode()
    assert "data-confirm" in html and "disabled" not in html.split("Spare form")[1][:1500]
    response = _delete(client, tournament, spare)
    assert not DocumentType.objects.filter(pk=spare.pk).exists()
    assert "Deleted Spare form." in response.content.decode()


def test_a_used_template_has_a_disabled_delete_and_the_server_refuses(
    client, tournament, league, host
):
    used = _make(tournament, "Used form")
    add_document(league, used)
    html = client.get(_url(tournament)).content.decode()
    assert "In use by 1 document (SOC)" in html
    assert re.search(r"<button[^>]*\bdisabled\b[^>]*>Delete</button>", html)
    response = _delete(client, tournament, used)
    assert DocumentType.objects.filter(pk=used.pk).exists()
    assert "In use by 1 document" in response.content.decode()
    assert "Deleted Used form." not in response.content.decode()


def test_a_committee_cannot_delete_another_sports_or_everyones_template(client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    _rescue_committee(client, tournament)
    soccer = _make(tournament, "Soccer form", "soccer")
    everyone = _make(tournament, "Common form", "")
    mine = _make(tournament, "Rescue form", "rescue")
    for other in (soccer, everyone):
        assert (
            client.post(_url(tournament), {"action": "delete", "type": other.pk}).status_code == 404
        )
        assert DocumentType.objects.filter(pk=other.pk).exists()
    assert _delete(client, tournament, mine).status_code == 200
    assert not DocumentType.objects.filter(pk=mine.pk).exists()


def test_an_archived_tournament_refuses_a_delete(client, tournament, host):
    from core.tests.archive_lock_helpers import set_archived

    spare = _make(tournament, "Spare form")
    set_archived(tournament, True)
    client.post(_url(tournament), {"action": "delete", "type": spare.pk})
    assert DocumentType.objects.filter(pk=spare.pk).exists()


# --- delete (site) -------------------------------------------------------------------------------


def test_deleting_a_site_template_leaves_its_copies(client, tournament, league):
    copy = tournament_type(tournament, "poster")
    site = copy.source
    document = add_document(league, copy)
    _superuser(client)
    page = client.get(SITE).content.decode()
    assert "Tournament copies made from it are independent" in page
    response = client.post(SITE, {"action": "delete", "type": site.pk}, follow=True)
    assert "Deleted " + site.name + "." in response.content.decode()
    assert not DocumentType.objects.filter(pk=site.pk).exists()
    copy.refresh_from_db()
    document.refresh_from_db()
    assert copy.source_id is None and document.type_id == copy.pk


def test_a_site_delete_cannot_reach_a_tournament_template(client, tournament):
    mine = _make(tournament, "Mine")
    _superuser(client)
    assert client.post(SITE, {"action": "delete", "type": mine.pk}).status_code == 404
    assert DocumentType.objects.filter(pk=mine.pk).exists()


def test_only_the_superuser_deletes_a_site_template(client, tournament, host):
    site = _site("Keep")
    assert client.post(SITE, {"action": "delete", "type": site.pk}).status_code == 403
    assert DocumentType.objects.filter(pk=site.pk).exists()


def test_the_site_library_has_one_tools_card_above_the_list(client):
    _site("Site one")
    _superuser(client)
    html = client.get(SITE).content.decode()
    tools = html.index("Library tools")
    for part in ("Create template", ">Import<", "Export the library"):
        assert html.index(part) > tools
        assert html.index(part) < html.index("fbar")
    assert html.index("fbar") < html.index("Site library")


# --- filters -------------------------------------------------------------------------------------


def test_the_tournament_filter_narrows_both_lists_by_name_and_league_and_is_saved(
    client, tournament, league, host
):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    _make(tournament, "Alpha form", "soccer")
    _make(tournament, "Beta form", "rescue")
    _make(tournament, "Gamma form", "")
    _site("Alpha site", "soccer")
    _site("Beta site", "rescue")
    url = _url(tournament)

    page = client.get(url, {"q": "alpha", "league": ""})
    assert [r["type"].name for r in page.context["types"]] == ["Alpha form"]
    assert [r["type"].name for r in page.context["library"]] == ["Alpha site"]
    assert "2 of 5 templates" in page.content.decode()

    page = client.get(url, {"q": "", "league": league.pk})  # SOC: Everyone's and soccer's
    assert {r["type"].name for r in page.context["types"]} == {"Alpha form", "Gamma form"}
    assert {r["type"].name for r in page.context["library"]} == {"Alpha site"}

    restored = client.get(url)  # saved: the league filter comes back
    assert "Showing your saved filter" in restored.content.decode()
    assert {r["type"].name for r in restored.context["types"]} == {"Alpha form", "Gamma form"}
    assert UserPreference.objects.filter(tournament=tournament, key="documents_types").exists()

    cleared = client.get(url, {"clear": 1})
    assert len(cleared.context["types"]) == 3


def test_the_site_filter_narrows_by_name_and_for_and_is_saved(client):
    _site("Alpha form", "soccer")
    _site("Beta form", "rescue")
    _site("Gamma form", "")
    admin = _superuser(client)

    page = client.get(SITE, {"q": "form", "audience": "everyone"})
    assert [r["type"].name for r in page.context["types"]] == ["Gamma form"]
    assert "1 of 3 templates" in page.content.decode()

    page = client.get(SITE, {"q": "alpha", "audience": ""})
    assert [r["type"].name for r in page.context["types"]] == ["Alpha form"]

    page = client.get(SITE, {"q": "", "audience": "rescue"})
    assert [r["type"].name for r in page.context["types"]] == ["Beta form"]
    options = re.findall(r'<option value="([^"]*)"', page.content.decode().split("f-type-for")[2])
    assert options == ["", "everyone", "rescue", "onstage", "soccer"]

    restored = client.get(SITE)
    assert [r["type"].name for r in restored.context["types"]] == ["Beta form"]
    assert "Showing your saved filter" in restored.content.decode()
    assert UserPreference.objects.filter(
        user=admin, tournament=None, key="documents_site_types"
    ).exists()
    assert len(client.get(SITE, {"clear": 1}).context["types"]) == 3


# --- status tab ----------------------------------------------------------------------------------


def test_the_reviewer_bar_orders_its_controls_like_the_first_bar(client, tournament, host):
    html = client.get(
        reverse("documents:submissions", kwargs={"slug": tournament.slug})
    ).content.decode()
    first = html.split('id="f-q"')[0].rindex("fbar-label")
    positions = [
        html.index(marker)
        for marker in ('id="sub-league', 'id="f-item"', 'id="f-status"', 'id="f-q"')
    ]
    assert positions == sorted(positions) and first
    reviewer = [
        html.index(marker)
        for marker in ('id="rev-league', 'id="r-document"', 'id="r-status"', 'id="r-q"')
    ]
    assert reviewer == sorted(reviewer)
