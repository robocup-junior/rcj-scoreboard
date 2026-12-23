"""One editor page for documents and templates; Save and Cancel return to where Edit was clicked."""

from urllib.parse import urlencode

import pytest
from django.db import connection
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import UserFactory
from documents.models import Document, DocumentType
from documents.tests.factories import add_url, editor_data, seed_item, tournament_type
from tests.helpers import race_writes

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
        requirement="optional", late_policy="accept_late",
        late_penalty_percent="0", blocks_json="[]",
    )  # fmt: skip
    return client.post(url, {**data, "name": "Doc", **over})


def test_save_and_cancel_return_to_where_edit_was_clicked_for_documents_and_templates(
    client, tournament, league, hub_url
):
    """Every editor on one host session: slow because each facet is a form round trip on the same
    document and copies."""
    _host(client, tournament)
    config, _ = seed_item(league, "poster")
    copy = tournament_type(tournament, "poster")
    url = _doc_url(tournament, league, config)
    back = f"{hub_url}?sport=soccer"
    resp = _doc_post(client, f"{url}?{urlencode({'next': back})}", name="Renamed")
    assert resp.status_code == 302 and resp["Location"] == back
    config.refresh_from_db()
    assert config.name == "Renamed"
    assert [str(m) for m in resp.wsgi_request._messages] == ["Document saved."]
    assert _doc_post(client, url)["Location"] == hub_url, "without next it goes to the hub"
    evil = f"{url}?{urlencode({'next': 'https://evil.example/x'})}"
    assert _doc_post(client, evil)["Location"] == hub_url, "a foreign next is ignored"
    resp = _doc_post(client, f"{url}?{urlencode({'next': hub_url})}", name="  ")
    assert resp.status_code == 400
    html = resp.content.decode()
    assert f'name="next" value="{hub_url}"' in html and f'href="{hub_url}">Cancel' in html

    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    tab = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})

    def save(url):
        form = client.get(url).context["form"]
        return client.post(url, _data(form, blocks_json="[]"))

    assert save(edit)["Location"] == tab
    assert save(f"{edit}?next=//evil.example")["Location"] == tab

    site = DocumentType.objects.create(tournament=None, name="Site one", blocks=[])
    site_edit = reverse("documents:type_edit", kwargs={"pk": site.pk})
    library = reverse("documents:types")
    form = client.get(site_edit).context["form"]
    assert client.post(site_edit, _data(form, blocks_json="[]"))["Location"] == library

    template = tournament_type(tournament, "tdp")
    added_back = f"{hub_url}?sport=soccer#league-{league.pk}"
    add = f"{add_url(league, type=template.pk, name='')}&{urlencode({'next': added_back})}"
    page = client.get(add)
    html = page.content.decode()
    assert page.context["cancel_url"] == added_back and "Team access" not in html
    assert "Update general from template" not in html  # nothing to update until saved
    resp = client.post(add, editor_data(page))
    assert resp["Location"] == added_back
    assert Document.objects.filter(league=league, name="Team description paper").exists()
    assert [str(m) for m in resp.wsgi_request._messages] == [
        f"Added Team description paper to {league.abbrev}."
    ]

    delete = reverse(
        "documents:delete",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    config.refresh_from_db()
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


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
def test_a_site_template_save_waits_for_a_concurrent_save_and_keeps_it(client, tournament):
    """The site editors have no tournament lock: the form's own check must wait on the row."""
    _host(client, tournament)
    site = DocumentType.objects.create(tournament=None, name="Site one", blocks=[])
    edit = reverse("documents:type_edit", kwargs={"pk": site.pk})
    draft = _data(client.get(edit).context["form"], blocks_json="[]", name="My draft")

    def theirs():
        row = DocumentType.objects.select_for_update().get(pk=site.pk)
        row.name = "Theirs"
        row.save()

    response = race_writes(theirs, lambda: client.post(edit, draft))

    assert response.status_code == 409
    site.refresh_from_db()
    assert site.name == "Theirs"
