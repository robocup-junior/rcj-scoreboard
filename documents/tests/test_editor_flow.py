"""One editor page for documents and templates; Save and Cancel return to where Edit was clicked."""

from urllib.parse import quote, urlencode

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import UserFactory
from documents.models import Document, DocumentType
from documents.tests.factories import seed_item, tournament_type

pytestmark = pytest.mark.django_db


def _host(client, tournament):
    user = UserFactory(is_superuser=True)
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)


def _doc_url(tournament, league, config):
    return reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )


def _data(form, **over):
    data = {n: form[n].value() for n in form.fields}
    data.update(blocks_editor="json", **over)
    return {k: ("" if v is None else v) for k, v in data.items()}


def _doc_post(client, url, **over):
    form = client.get(url).context["form"]
    data = _data(
        form,
        requirement="optional", hand_in="form", formats="", late_policy="accept_late",
        late_penalty_percent="0", blocks_json="[]",
    )  # fmt: skip
    return client.post(url, {**data, "name": "Doc", **over})


def test_document_save_returns_to_next_with_the_flash(client, tournament, league, hub_url):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    url = _doc_url(tournament, league, config)
    back = f"{hub_url}?sport=soccer"
    resp = _doc_post(client, f"{url}?{urlencode({'next': back})}", name="Renamed")
    assert resp.status_code == 302 and resp["Location"] == back
    config.refresh_from_db()
    assert config.name == "Renamed"
    assert [str(m) for m in resp.wsgi_request._messages] == ["Document saved."]


def test_document_save_without_next_goes_to_the_hub_and_ignores_a_foreign_next(
    client, tournament, league, hub_url
):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    url = _doc_url(tournament, league, config)
    assert _doc_post(client, url)["Location"] == hub_url
    evil = f"{url}?{urlencode({'next': 'https://evil.example/x'})}"
    assert _doc_post(client, evil)["Location"] == hub_url


def test_failed_save_stays_on_the_editor_and_keeps_next(client, tournament, league, hub_url):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    url = f"{_doc_url(tournament, league, config)}?{urlencode({'next': hub_url})}"
    resp = _doc_post(client, url, name="  ")
    assert resp.status_code == 400
    html = resp.content.decode()
    assert f'name="next" value="{hub_url}"' in html and f'href="{hub_url}">Cancel' in html


def test_tournament_template_save_goes_to_next_or_the_templates_tab(client, tournament):
    _host(client, tournament)
    copy = tournament_type(tournament, "poster")
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    tab = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})

    def save(url):
        form = client.get(url).context["form"]
        return client.post(url, _data(form, blocks_json="[]"))

    assert save(edit)["Location"] == tab
    other = reverse("documents:hub", kwargs={"slug": tournament.slug})
    assert save(f"{edit}?{urlencode({'next': other})}")["Location"] == other
    assert save(f"{edit}?next=//evil.example")["Location"] == tab


def test_site_template_save_goes_to_next_or_the_library(client, tournament):
    _host(client, tournament)
    site = DocumentType.objects.create(tournament=None, name="Site one", blocks=[])
    edit = reverse("documents:type_edit", kwargs={"pk": site.pk})
    library = reverse("documents:types")
    form = client.get(edit).context["form"]
    assert client.post(edit, _data(form, blocks_json="[]"))["Location"] == library
    back = f"{library}?q=x"
    assert (
        client.post(f"{edit}?{urlencode({'next': back})}", _data(form, blocks_json="[]"))[
            "Location"
        ]
        == back
    )


def test_the_edit_links_carry_the_page_they_are_on(client, tournament, league, hub_url):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    copy = tournament_type(tournament, "poster")
    assert f'?next={quote(hub_url)}">Edit</a>' in client.get(hub_url).content.decode()
    tab = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    assert f'href="{edit}?{urlencode({"next": tab})}"' in client.get(tab).content.decode()
    library = reverse("documents:types")
    site = copy.source
    original = reverse("documents:type_edit", kwargs={"pk": site.pk})
    assert (
        f'href="{original}?{urlencode({"next": library})}"' in client.get(library).content.decode()
    )
    assert f'href="{original}?{urlencode({"next": tab})}"' in client.get(tab).content.decode()
    assert config.pk


def test_one_template_renders_all_three_editors(client, tournament, league):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    copy = tournament_type(tournament, "poster")
    doc = client.get(_doc_url(tournament, league, config))
    mine = client.get(
        reverse("documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    )
    site = client.get(reverse("documents:type_edit", kwargs={"pk": copy.source.pk}))
    for page in (doc, mine, site):
        names = [t.name for t in page.templates]
        assert "documents/editor.html" in names
        assert 'id="document-config-form"' in page.content.decode()
    d, m, s = (p.content.decode() for p in (doc, mine, site))
    assert "Team access" in d and 'name="default_deadline"' in d
    assert "Team access" not in m
    assert "Delete this document" not in d  # deleting is on the hub row, not in the editor
    assert 'name="default_deadline"' not in m and 'name="audience"' in m and 'name="year"' in m
    assert "Update from library" in m and "Update from library" not in s
    assert 'name="audience"' in s and 'name="audience"' not in d


def test_a_template_add_stays_on_the_hub_and_an_empty_one_opens_the_editor(
    client, tournament, league, hub_url
):
    _host(client, tournament)
    template = tournament_type(tournament, "tdp")
    sport_hub = f"{hub_url}?sport=soccer"
    resp = client.post(sport_hub, {"action": "add_item", "league": league.pk, "type": template.pk})
    assert resp["Location"] == f"{sport_hub}#league-{league.pk}"
    assert Document.objects.filter(league=league, name="Team description paper").exists()
    assert [str(m) for m in resp.wsgi_request._messages] == [
        f"Added Team description paper to {league.abbrev}."
    ]
    resp = client.post(
        sport_hub, {"action": "add_item", "league": league.pk, "type": "", "name": "Safety"}
    )
    new = Document.objects.get(league=league, name="Safety")
    back = f"{sport_hub}#league-{league.pk}"
    assert resp["Location"] == f"{_doc_url(tournament, league, new)}?{urlencode({'next': back})}"
    resp = client.post(hub_url, {"action": "add_item", "league": league.pk, "type": "", "name": ""})
    assert resp.status_code == 302 and Document.objects.filter(league=league).count() == 2


def test_delete_asks_in_a_pop_up_on_the_hub_row_and_returns_to_the_hub(
    client, tournament, league, hub_url
):
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    delete = reverse(
        "documents:delete",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    back = f"{hub_url}?sport=soccer"
    hub = client.get(back).content.decode()
    assert f'action="{delete}"' in hub
    assert (
        f'data-confirm="Delete {config.name} from {league.abbrev}?' in hub
        and "set its requirement to Off" in hub
    )
    assert client.get(delete).status_code == 405  # no confirmation page any more
    assert Document.objects.filter(pk=config.pk).exists()
    resp = client.post(delete, {"next": back})
    assert resp.status_code == 302 and resp["Location"] == back
    assert not Document.objects.filter(pk=config.pk).exists()
