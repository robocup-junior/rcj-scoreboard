"""The standard hand-in items are rows, seeded by the button only; Add item offers the rest."""

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import LeagueFactory, UserFactory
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
from documents.types import default_blocks
from tests.helpers import give_permission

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


def _detail(league):
    return reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_creating_a_soccer_league_creates_no_items(client, tournament):
    login_host(client, tournament)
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
    from documents.types import templates_for_league

    assert not templates_for_league(league).exists()
    tournament_type(tournament, "tdp")
    tournament_type(tournament, "community_award")
    assert [t.name for t in templates_for_league(league)] == [
        "Community award vote",
        "Team description paper",
    ]


def test_add_opens_an_unsaved_editor_and_cancel_leaves_nothing(client, tournament, league):
    login_host(client, tournament)
    template = tournament_type(tournament, "tdp")
    for query in ({"type": template.pk, "name": ""}, {"type": "", "name": "Safety form"}):
        page = client.get(add_url(league, **query))
        assert page.status_code == 200
        assert page.context["cancel_url"].endswith(f"#league-{league.pk}")
    assert not Document.objects.filter(league=league).exists()


def test_save_creates_one_document_with_the_template_content(client, tournament, league, hub_url):
    login_host(client, tournament)
    template = tournament_type(tournament, "tdp")
    response = add_and_save(client, league, type=template.pk, name="")
    assert response.status_code == 302
    assert response["Location"] == f"{hub_url}#league-{league.pk}"
    document = Document.objects.get(league=league)
    assert (document.name, document.type_id, document.tournament_id) == (
        "Team description paper",
        template.pk,
        tournament.pk,
    )
    assert document.blocks == template.blocks and document.hand_in == template.hand_in
    assert list(document.review_blocks.values_list("title", flat=True)) == [
        block["title"] for block in template.rubric
    ]


def test_a_template_adds_again_without_a_name(client, tournament, league):
    login_host(client, tournament)
    template = tournament_type(tournament, "tdp")
    for _ in range(3):
        add_and_save(client, league, type=template.pk, name="  ")
    assert list(
        Document.objects.filter(league=league).order_by("pk").values_list("name", flat=True)
    ) == ["Team description paper", "Team description paper (2)", "Team description paper (3)"]


def test_a_taken_name_is_refused_on_add_and_on_save(client, tournament, league, hub_url):
    login_host(client, tournament)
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


def test_an_empty_document_needs_a_name(client, tournament, league, hub_url):
    login_host(client, tournament)
    for response in (
        client.get(add_url(league, type="", name=" ")),
        client.post(add_url(league, type="", name=" "), {"name": "Poster"}),
    ):
        assert response.status_code == 302
        assert response["Location"] == f"{hub_url}#league-{league.pk}"
    assert not Document.objects.filter(league=league).exists()


def test_a_save_with_errors_stores_nothing(client, tournament, league):
    login_host(client, tournament)
    template = tournament_type(tournament, "tdp")
    url = add_url(league, type=template.pk)
    response = client.post(url, {**editor_data(client.get(url)), "name": ""})
    assert response.status_code == 400 and "name" in response.context["form"].errors
    assert not Document.objects.filter(league=league).exists()


def test_a_new_hand_in_mode_gets_its_own_questions_on_the_first_save(client, tournament, league):
    login_host(client, tournament)
    url = add_url(league, type="", name="Poster")
    client.post(url, {**editor_data(client.get(url)), "hand_in": "file"})
    document = Document.objects.get(league=league)
    assert document.hand_in == "file" and document.blocks == default_blocks("file", "Poster")


@pytest.mark.parametrize("raw", ["abc", "other-tournament"])
def test_a_template_of_another_tournament_or_garbage_is_a_404(client, tournament, league, raw):
    from core.tests.factories import TournamentFactory

    login_host(client, tournament)
    if raw == "other-tournament":
        raw = tournament_type(TournamentFactory(), "tdp").pk
    assert client.get(add_url(league, type=raw)).status_code == 404


def test_add_document_offers_everyone_and_own_sport_templates_only(tournament):
    from documents.types import templates_for_league

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    for name, audience in (("For all", ""), ("For rescue", "rescue"), ("For soccer", "soccer")):
        DocumentType.objects.create(tournament=tournament, name=name, audience=audience)
    other = LeagueFactory().tournament
    DocumentType.objects.create(tournament=other, name="Elsewhere", audience="")
    assert [t.name for t in templates_for_league(rescue)] == ["For all", "For rescue"]


def test_the_hub_offers_each_league_its_own_templates(client, tournament, league, hub_url):
    login_host(client, tournament)
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    DocumentType.objects.create(tournament=tournament, name="For rescue", audience="rescue")
    DocumentType.objects.create(tournament=tournament, name="For soccer", audience="soccer")
    html = client.get(hub_url).content.decode()
    card = {lg: html.split(f'-title">{lg.abbrev} ')[1] for lg in (league, rescue)}
    soccer_card = card[league].split("</details>")[0]
    rescue_card = card[rescue].split("</details>")[0]
    assert "From template: For soccer" in soccer_card and "For rescue" not in soccer_card
    assert "From template: For rescue" in rescue_card and "For soccer" not in rescue_card
    rescue_template = DocumentType.objects.get(name="For soccer")
    response = client.get(add_url(rescue, type=rescue_template.pk))
    assert response.status_code == 404  # not on offer there


def test_a_document_must_have_a_name_in_the_editor(client, tournament, league):
    login_host(client, tournament)
    config, _ = seed_item(league, "poster")
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    page = client.get(url)
    data = {
        f: ("" if v is None else v)
        for f, v in page.context["form"].initial.items()
        if v is not None
    }
    data.update(
        requirement="optional", hand_in="form", formats="", late_policy="accept_late",
        late_penalty_percent="0", blocks_json="[]", blocks_editor="json", name="  ",
    )  # fmt: skip
    response = client.post(url, data)
    assert response.status_code == 400 and "name" in response.context["form"].errors
    config.refresh_from_db()
    assert config.name == "Poster (PDF upload)"


def test_no_created_together_choice(client, tournament, league):
    login_host(client, tournament)
    config, _ = seed_item(league, "poster")
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    html = client.get(url).content.decode()
    assert "These leagues" not in html and "Who hands this in" not in html


def test_team_access_keeps_enabled_and_public_columns(client, tournament, league):
    from core.tests.factories import TeamFactory

    login_host(client, tournament)
    config, _ = seed_item(league, "poster")
    team = TeamFactory(league=league, name="Alpha")
    url = reverse(
        "documents:teams",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    html = client.get(url).content.decode()
    assert "<th>Enabled</th>" in html and "<th>Public</th>" in html
    response = client.post(url, {"team_pk": team.pk, "public": "on", "penalty_percent": "0"})
    assert response.status_code == 302
    submission = config.submissions.get(team=team)
    assert submission.public and not submission.enabled


def test_rescue_committee_adds_a_document_from_an_everyone_template(client, tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    template = DocumentType.objects.create(tournament=tournament, name="Common", audience="")
    user = UserFactory()
    give_permission(user, tournament, "rescue.committee")
    client.force_login(user)
    response = add_and_save(client, rescue, type=template.pk)
    assert response.status_code == 302
    assert Document.objects.get(name="Common").league_id == rescue.pk


def test_a_blank_document_and_a_blank_template_start_the_same(tournament, league):
    from documents.types import blank_type_fields

    document = add_document(league, name="Safety form")
    template = DocumentType.objects.create(
        tournament=tournament, **blank_type_fields("Safety form")
    )
    shared = (
        "requirement",
        "hand_in",
        "max_file_mb",
        "max_length",
        "late_policy",
        "late_penalty_percent",
        "counts_toward_ranking",
        "deadline_zone",
        "blocks",
        "description",
    )
    assert {f: getattr(document, f) for f in shared} == {f: getattr(template, f) for f in shared}
    assert document.file_formats == template.formats == []
    assert document.is_unscored and template.unscored
    assert document.late_policy == "accept_late"


def test_the_document_and_template_editors_share_their_fields(client, tournament, league):
    login_host(client, tournament)
    config, _ = seed_item(league, "poster")
    copy = tournament_type(tournament, "poster")
    doc = client.get(
        reverse(
            "documents:settings",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
        )
    ).context["form"]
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


def test_the_add_editor_tab_links_keep_the_choice(client, tournament, league):
    login_host(client, tournament)
    page = client.get(add_url(league, type="", name="Safety form"))
    blocks = next(t for t in page.context["editor_tabs"] if "tab=blocks" in t["url"])
    assert client.get(blocks["url"]).status_code == 200  # not bounced for a missing name


def test_the_add_editor_picker_lists_only_a_league_the_caller_configures(
    client, tournament, league
):
    url = reverse("documents:add_files", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})
    login_host(client, tournament)
    assert [f["key"] for f in client.get(url).json()["folders"]] == ["league", "sport", "everyone"]
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    client.force_login(user)
    assert client.get(url).status_code == 200  # the caller's own sport
    rescue_files = reverse("documents:add_files", kwargs={"slug": tournament.slug, "abbrev": "RL"})
    assert client.get(rescue_files).status_code == 403
    assert client.post(add_url(rescue, type="", name="Sneaky"), {}).status_code == 403
    assert not Document.objects.filter(league=rescue).exists()


def test_archived_tournament_hides_add_and_redirects_the_add_page(
    client, tournament, league, hub_url
):
    from core.archive import ARCHIVED_MESSAGE

    login_host(client, tournament)
    tournament.is_archived = True
    tournament.save()
    assert b"Add document" not in client.get(hub_url).content
    page = client.get(add_url(league, type="", name="Safety form"), follow=True)
    assert page.redirect_chain[0][0].endswith(f"#league-{league.pk}")
    assert ARCHIVED_MESSAGE in page.content.decode()


def test_save_after_the_template_was_deleted_keeps_the_typed_form(client, tournament, league):
    login_host(client, tournament)
    template = tournament_type(tournament, "tdp")
    url = add_url(league, type=template.pk)
    data = {**editor_data(client.get(url)), "name": "My typed name"}
    template.delete()
    page = client.post(url, data)
    assert page.status_code == 400
    assert "The template was deleted; choose another or start empty." in page.content.decode()
    assert page.context["form"]["name"].value() == "My typed name"
    assert not Document.objects.filter(league=league).exists()
