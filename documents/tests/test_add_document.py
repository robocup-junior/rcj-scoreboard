"""The standard hand-in items are rows, seeded by the button only; Add item offers the rest."""

import pytest
from django.urls import reverse

from core.archive import ARCHIVED_MESSAGE
from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Document, DocumentType
from documents.tests.factories import (
    add_and_save,
    add_document,
    add_url,
    editor_data,
    login_host,
    seed_item,
    tournament_type,
)
from documents.types import blank_type_fields, templates_for_league
from tests.helpers import give_permission
from tests.world import module_world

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


def build():
    tournament = TournamentFactory()
    return tournament, LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


world = module_world(build)


@pytest.fixture
def tournament(world):
    return world[0]


@pytest.fixture
def league(world):
    return world[1]


def test_adding_a_document_from_a_template_or_empty_and_what_stops_it(
    client, tournament, league, hub_url
):
    """The add flow on one league: slow because each step is a host request on the same
    league, and they share its templates and documents."""
    login_host(client, tournament)
    assert not templates_for_league(league).exists()
    template = tournament_type(tournament, "tdp")
    award = tournament_type(tournament, "community_award")
    assert [t.name for t in templates_for_league(league)] == [
        "Community award vote",
        "Team description paper",
    ], "the tournament's types are offered, not the site library"

    page = client.get(add_url(league, type=template.pk, name=""))
    assert page.status_code == 200
    assert page.context["cancel_url"].endswith(f"#league-{league.pk}")
    assert not Document.objects.filter(league=league).exists(), "opening the editor saves nothing"

    response = add_and_save(client, league, type=template.pk, name="")
    assert response.status_code == 302
    assert response["Location"] == f"{hub_url}#league-{league.pk}"
    document = Document.objects.get(league=league)
    assert (document.name, document.type_id, document.tournament_id) == (
        "Team description paper",
        template.pk,
        tournament.pk,
    )
    assert document.blocks == template.blocks
    add_and_save(client, league, type=template.pk, name="  ")
    assert list(
        Document.objects.filter(league=league).order_by("pk").values_list("name", flat=True)
    ) == ["Team description paper", "Team description paper (2)"], "it adds again, numbered"
    count = Document.objects.filter(league=league).count()

    url = add_url(league, type="", name="Safety form")
    page = client.get(url)
    add_and_save(client, league, type="", name="Safety form")
    assert Document.objects.get(league=league, name="Safety form").type_id is None
    # On Add: back to the hub with a message.
    response = client.get(add_url(league, type="", name="safety FORM"))
    assert response.status_code == 302 and response["Location"] == f"{hub_url}#league-{league.pk}"
    # On Save: an editor opened before the other was saved.
    response = client.post(url, editor_data(page))
    assert response.status_code == 400 and "name" in response.context["form"].errors
    assert Document.objects.filter(league=league, name__iexact="safety form").count() == 1
    count += 1

    response = client.get(add_url(league, type="", name=" "))
    assert response.status_code == 302
    assert response["Location"] == f"{hub_url}#league-{league.pk}"
    url = add_url(league, type=template.pk)
    response = client.post(url, {**editor_data(client.get(url)), "name": ""})
    assert response.status_code == 400 and "name" in response.context["form"].errors
    assert Document.objects.filter(league=league).count() == count, (
        "a save with errors stores nothing"
    )
    assert client.get(add_url(league, type="abc")).status_code == 404

    url = add_url(league, type=award.pk)
    data = {**editor_data(client.get(url)), "name": "My typed name"}
    award.delete()
    page = client.post(url, data)
    assert page.status_code == 400
    assert "The template was deleted; choose another or start empty." in page.content.decode()
    assert page.context["form"]["name"].value() == "My typed name"
    assert Document.objects.filter(league=league).count() == count


def test_a_seeded_item_its_editors_and_the_hub_offer_of_templates(
    client, tournament, league, hub_url
):
    login_host(client, tournament)
    first, created = seed_item(league, "poster")
    again, created_again = seed_item(league, "poster")
    assert created and not created_again and first.pk == again.pk
    first.delete()
    config, created_third = seed_item(league, "poster")
    assert created_third and config.pk != first.pk, "seeding twice gives a row only after a delete"

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    for name, audience in (("For all", ""), ("For rescue", "rescue"), ("For soccer", "soccer")):
        DocumentType.objects.create(tournament=tournament, name=name, audience=audience)
    assert [t.name for t in templates_for_league(rescue)] == ["For all", "For rescue"]
    rescue_template = DocumentType.objects.get(name="For soccer")
    assert client.get(add_url(rescue, type=rescue_template.pk)).status_code == 404  # not on offer

    settings_url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    page = client.get(settings_url)
    data = {
        f: ("" if v is None else v)
        for f, v in page.context["form"].initial.items()
        if v is not None
    }
    data.update(
        requirement="optional", late_policy="accept_late",
        late_penalty_percent="0", blocks_json="[]", blocks_editor="json", name="  ",
    )  # fmt: skip
    response = client.post(settings_url, data)
    assert response.status_code == 400 and "name" in response.context["form"].errors
    config.refresh_from_db()
    assert config.name == "Poster (PDF upload)", "a document must have a name in the editor"

    team = TeamFactory(league=league, name="Alpha")
    url = reverse(
        "documents:teams",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    response = client.post(url, {"team_pk": team.pk, "public": "on", "penalty_percent": "0"})
    assert response.status_code == 302
    submission = config.submissions.get(team=team)
    assert submission.public and not submission.enabled

    copy = tournament_type(tournament, "poster")
    doc = page.context["form"]
    tmpl = client.get(
        reverse("documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    ).context["form"]
    shared = [f for f in doc.ORDER if f != "default_deadline"]
    assert [f for f in tmpl.ORDER if f not in ("audience", "year")] == shared
    for name in shared:
        assert (doc[name].label, doc[name].field.__class__) == (
            tmpl[name].label,
            tmpl[name].field.__class__,
        )
    assert "max_length" in shared
    # The deadline is the document's, For and Year the template's.
    assert "default_deadline" in doc.fields and "default_deadline" not in tmpl.fields
    assert "audience" in tmpl.fields and "audience" not in doc.fields

    document = add_document(league, name="Safety form")
    blank = DocumentType.objects.create(tournament=tournament, **blank_type_fields("Safety form"))
    fields = (
        "requirement",
        "max_length",
        "late_policy",
        "late_penalty_percent",
        "counts_toward_ranking",
        "deadline_zone",
        "blocks",
        "description",
    )
    assert {f: getattr(document, f) for f in fields} == {f: getattr(blank, f) for f in fields}
    assert document.is_unscored and blank.unscored
    assert document.late_policy == "accept_late", "a blank document and template start the same"

    tournament.is_archived = True
    tournament.save()
    assert b"Add document" not in client.get(hub_url).content
    page = client.get(add_url(league, type="", name="Safety form"), follow=True)
    assert page.redirect_chain[0][0].endswith(f"#league-{league.pk}")
    assert ARCHIVED_MESSAGE in page.content.decode()


def test_a_league_starts_empty_and_each_committee_adds_only_in_its_own_sport(
    client, tournament, league
):
    login_host(client, tournament)
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    client.post(url, {**_LEAGUE_FORM, "abbrev": "NEW"}, follow=True)
    created = League.objects.get(tournament=tournament, abbrev="NEW")
    assert not Document.objects.filter(league=created).exists(), "a new league has no items"

    files = reverse(
        "documents:add_files", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    assert [f["key"] for f in client.get(files).json()["folders"]] == [
        "league",
        "sport",
        "everyone",
    ]
    template = DocumentType.objects.create(tournament=tournament, name="Common", audience="")
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    client.force_login(user)
    assert client.get(files).status_code == 200  # the caller's own sport
    rescue_files = reverse("documents:add_files", kwargs={"slug": tournament.slug, "abbrev": "RL"})
    assert client.get(rescue_files).status_code == 403
    assert client.post(add_url(rescue, type="", name="Sneaky"), {}).status_code == 403
    assert not Document.objects.filter(league=rescue).exists()

    committee = UserFactory()
    give_permission(committee, tournament, "rescue.committee")
    client.force_login(committee)
    response = add_and_save(client, rescue, type=template.pk)
    assert response.status_code == 302
    assert Document.objects.get(name="Common").league_id == rescue.pk
