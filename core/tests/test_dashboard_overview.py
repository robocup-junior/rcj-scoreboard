"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

import re

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def host_client(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return client


def _dashboard(client, tournament):
    response = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    return response.content.decode()


def test_the_dashboard_has_no_page_buttons_the_sidebar_already_links(host_client, tournament):
    """Schedule, Calendar and Fields & rooms are in the sidebar; the dashboard repeats none of
    them as a header button, and has no action buttons at the top at all."""
    html = _dashboard(host_client, tournament)
    slug = tournament.slug
    pages = {
        "Schedule": reverse("soccer:schedule", kwargs={"slug": slug}),
        "Calendar": reverse("tournament:calendar", kwargs={"slug": slug}),
        "Fields & rooms": reverse("tournament:locations", kwargs={"slug": slug}),
    }
    assert "main-head-actions" not in html
    for label, url in pages.items():
        assert f'class="btn" href="{url}">{label.replace("&", "&amp;")}</a>' not in html
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert f'href="{pages["Calendar"]}"' in sidebar
    assert f'href="{pages["Fields & rooms"]}"' in sidebar


def test_visibility_on_the_dashboard_is_a_shortcut_to_edit(host_client, tournament):
    html = _dashboard(host_client, tournament)
    edit = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    assert "data-visibility-strip" in html and "Make public" in html
    assert f'href="{edit}">Edit settings</a>' in html


def test_archive_and_delete_are_on_the_settings_page_not_the_dashboard(host_client, tournament):
    slug = tournament.slug
    archive = reverse("tournament:archive", kwargs={"slug": slug})
    delete = reverse("tournament:delete", kwargs={"slug": slug})
    dashboard = _dashboard(host_client, tournament)
    assert archive not in dashboard and delete not in dashboard
    settings = host_client.get(reverse("tournament:edit", kwargs={"slug": slug})).content.decode()
    assert f'href="{archive}"' in settings and f'href="{delete}"' in settings


def test_a_todo_card_is_open_only_while_something_is_needed(host_client, tournament):
    from core.tests.factories import LeagueFactory, StageFactory
    from soccer.tests.factories import MatchFactory

    league = LeagueFactory(tournament=tournament, abbrev="NDQ")
    MatchFactory(stage=StageFactory(league=league))  # a match without a time: a needed to-do
    html = _dashboard(host_client, tournament)
    cards = html.split('<div data-todo-league="')[1:]
    assert any(card.startswith("NDQ") for card in cards)
    for card in cards:
        opening = re.search(r'<details class="panel card-block"[^>]*>', card).group(0)
        assert opening.endswith(" open>") == ("needed</span>" in card), card[:40]


def test_catigoal_refresh_says_what_it_replaces(host_client, tournament):
    from core.tests.factories import LeagueFactory, StageFactory
    from soccer.tests.factories import MatchFactory

    tournament.external_ref = {"catigoal": {"slug": "RCJ-TEST"}}
    tournament.save(update_fields=["external_ref"])
    stage = StageFactory(league=LeagueFactory(tournament=tournament))
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 1}})
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 2}})
    MatchFactory(stage=stage)
    html = _dashboard(host_client, tournament)
    assert "Times, fields and teams of 2 imported matches that are still scheduled" in html
    assert "0 played or closed imported matches and 1 match added here are not touched" in html


def test_the_publish_table_marks_state_for_the_replace_warning(client, tournament):
    from core.tests.factories import LeagueFactory, StageFactory
    from soccer.tests.factories import MatchFactory

    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    MatchFactory(stage=stage, visibility="internal")
    url = reverse(
        "soccer:stage_publish",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    html = client.get(url).content.decode()
    assert 'data-state="internal"' in html and "data-label=" in html
