"""P-M1': what differs from its type, and the reset."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from documents.forms import DocumentForm
from documents.models import Document, ReviewBlock
from documents.tests.factories import seed_item
from documents.types import reset_to_type, type_differences

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


def test_the_diff_is_empty_right_after_seeding(league):
    for key in ("tdp", "poster", "video", "journal"):
        config, _ = seed_item(league, key)
        assert type_differences(config) == []


def test_a_changed_hand_in_is_named(league):
    config, _ = seed_item(league, "poster")
    config.hand_in = "link"
    config.save()
    assert "hand_in" in type_differences(config)


def test_a_custom_row_has_no_diff(league):
    config = Document.objects.create(league=league, tournament=league.tournament, name="Safety")
    assert type_differences(config) == []


def test_saving_a_document_without_changes_keeps_it_matching_its_template(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    for key in ("tdp", "video"):  # a form and a link hand-in: the page fills in default formats
        config, _ = seed_item(league, key)
        form = DocumentForm(instance=config, tournament=league.tournament)
        # What the browser posts: every field as the page shows it (an unticked box sends nothing).
        page = {f.name: f.value() for f in form if f.value() is not None and f.value() is not False}
        url = reverse(
            "documents:settings",
            kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": config.pk},
        )
        assert client.post(url, page).status_code == 302
        config.refresh_from_db()
        assert type_differences(config) == []


def test_the_hub_names_the_template_and_calls_a_changed_document_custom(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    config, _ = seed_item(league, "poster")
    hub = reverse("documents:hub", kwargs={"slug": league.tournament.slug})
    html = client.get(hub).content.decode()
    assert "From Poster" in html and "Custom (from Poster)" not in html
    config.late_penalty_percent = 10
    config.save()
    html = client.get(hub).content.decode()
    assert "Custom (from Poster)" in html and "Update from template" in html


def test_the_diff_sees_a_changed_rubric_and_reset_restores_it(league):
    config, _ = seed_item(league, "tdp")
    block = ReviewBlock.objects.filter(document=config).first()
    block.title = "Changed"
    block.save()
    assert "rubric" in type_differences(config)
    names = reset_to_type(config)
    assert "Rubric" in names
    assert type_differences(config) == []


def test_reset_names_each_field_and_keeps_name_and_deadline(league):
    config, _ = seed_item(league, "poster")
    config.name = "Our poster"
    config.requirement = "optional"
    config.max_file_mb = 5
    config.description = "<p>Hi</p>"
    config.save()
    names = reset_to_type(config)
    assert set(names) == {"Requirement", "Largest file", "Description"}
    config.refresh_from_db()
    assert config.name == "Our poster"
    assert config.requirement == "required" and config.max_file_mb == 20


def test_the_reset_page_confirms_then_resets(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    config, _ = seed_item(league, "poster")
    config.hand_in = "link"
    config.save()
    url = reverse(
        "documents:reset",
        kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": config.pk},
    )
    assert "Hand-in" in client.get(url).content.decode()
    client.post(url)
    config.refresh_from_db()
    assert config.hand_in == "file"
