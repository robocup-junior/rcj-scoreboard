"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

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


def test_the_dashboard_has_one_calendar_button(host_client, tournament):
    html = _dashboard(host_client, tournament)
    calendar = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    assert html.count(f'class="btn" href="{calendar}">Calendar</a>') == 1


def test_visibility_on_the_dashboard_is_a_shortcut_to_edit(host_client, tournament):
    html = _dashboard(host_client, tournament)
    edit = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    assert "data-visibility-strip" in html and "A shortcut" in html
    assert f'href="{edit}">Edit</a> (Public)' in html


def test_the_setup_checklist_and_its_switch_are_gone(host_client, tournament):
    from core.forms.tournament import TournamentUpdateForm

    assert "setup_checklist_hidden" not in TournamentUpdateForm(instance=tournament).fields
    url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    assert "setup checklist" not in host_client.get(url).content.decode()
    html = _dashboard(host_client, tournament)
    assert "setup-title" not in html and "Show the setup checklist" not in html
    assert "setup-checklist" not in html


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
    assert "Times, tables and teams of 2 imported matches that are still scheduled" in html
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


@pytest.mark.parametrize("name", ["setup/inspection.html", "materials/hub.html"])
def test_host_help_on_checklists_and_rubrics_says_defaults_are_pending_review(name):
    from pathlib import Path

    from django.conf import settings

    text = (Path(settings.BASE_DIR) / "templates" / name).read_text()
    assert "Default values pending review." in text
