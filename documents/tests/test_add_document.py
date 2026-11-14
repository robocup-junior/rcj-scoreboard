"""P-M1 / P-M2 / P-M1': the standard hand-in items are rows, seeded by the button only; Add item offers the rest."""

import pytest
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import Document, DocumentType
from documents.tests.factories import SITE_TYPE_NAMES, seed_item, seed_standard, tournament_type
from documents.types import add_document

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
    from documents.types import templates_for_league

    assert not templates_for_league(league).exists()
    tournament_type(tournament, "tdp")
    tournament_type(tournament, "community_award")
    assert [t.name for t in templates_for_league(league)] == [
        "Community award vote",
        "Team description paper",
    ]


def test_a_template_adds_again_without_a_name_and_stays_on_the_hub(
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
    assert responses[-1]["Location"] == f"{hub_url}#league-{league.pk}"
    assert last.type_id == template.pk and last.review_blocks.exists()
    # A name the host typed that is taken is still refused.
    client.post(hub_url, {**post, "name": "team description paper"})
    assert Document.objects.filter(league=league).count() == 3


def test_add_item_from_a_template_and_blank_and_duplicate_names(
    client, tournament, league, hub_url
):
    _login(client, tournament)
    seed_standard(league)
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


def test_add_document_offers_everyone_and_own_sport_templates_only(tournament):
    from documents.types import templates_for_league

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    for name, audience in (("For all", ""), ("For rescue", "rescue"), ("For soccer", "soccer")):
        DocumentType.objects.create(tournament=tournament, name=name, audience=audience)
    other = LeagueFactory().tournament
    DocumentType.objects.create(tournament=other, name="Elsewhere", audience="")
    assert [t.name for t in templates_for_league(rescue)] == ["For all", "For rescue"]


def test_the_hub_offers_each_league_its_own_templates(client, tournament, league, hub_url):
    _login(client, tournament)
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
    response = client.post(
        hub_url, {"action": "add_item", "league": rescue.pk, "type": rescue_template.pk}
    )
    assert response.status_code == 404  # not on offer there


def test_a_document_must_have_a_name_in_the_editor(client, tournament, league):
    _login(client, tournament)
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
    _login(client, tournament)
    config, _ = seed_item(league, "poster")
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": config.pk},
    )
    html = client.get(url).content.decode()
    assert "These leagues" not in html and "Who hands this in" not in html


def test_team_access_keeps_enabled_and_public_columns(client, tournament, league):
    from core.tests.factories import TeamFactory

    _login(client, tournament)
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


def test_rescue_committee_adds_a_document_from_an_everyone_template(client, tournament, hub_url):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    template = DocumentType.objects.create(tournament=tournament, name="Common", audience="")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    response = client.post(
        hub_url, {"action": "add_item", "league": rescue.pk, "type": template.pk}
    )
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
        "score_mode",
        "counts_toward_ranking",
        "deadline_zone",
        "blocks",
        "description",
    )
    assert {f: getattr(document, f) for f in shared} == {f: getattr(template, f) for f in shared}
    assert document.file_formats == template.formats == []
    assert document.is_unscored and template.unscored
    assert (document.late_policy, document.score_mode) == ("accept_late", "absolute")


def test_the_document_and_template_editors_share_their_fields(client, tournament, league):
    _login(client, tournament)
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
    assert "score_mode" in shared and "max_length" in shared
    # The deadline is the document's, For and Year the template's.
    assert "default_deadline" in doc.fields and "default_deadline" not in tmpl.fields
    assert "audience" in tmpl.fields and "audience" not in doc.fields
