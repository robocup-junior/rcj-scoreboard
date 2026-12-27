"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

import re

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    UserFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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


def test_the_host_dashboard_is_an_overview_with_shortcuts_to_their_proper_place(
    host_client, tournament
):
    """D-W-29. One tournament with a league, a catigoal feed and a match without a time, read
    from the host's dashboard (one slow page, twice: without and with a to-do filter), then its
    settings, delete and archive pages."""
    slug = tournament.slug
    tournament.external_ref = {"catigoal": {"slug": "RCJ-TEST"}}
    tournament.save(update_fields=["external_ref"])
    stage = StageFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 1}})
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 2}})
    MatchFactory(stage=stage)  # a match without a time: a needed to-do

    html = _dashboard(host_client, tournament)
    # Visibility is a shortcut to edit; archive and delete are not on the dashboard.
    edit = reverse("tournament:edit", kwargs={"slug": slug})
    assert "data-visibility-strip" in html and "Make public" in html
    assert f'href="{edit}">Edit settings</a>' in html
    archive = reverse("tournament:archive", kwargs={"slug": slug})
    delete = reverse("tournament:delete", kwargs={"slug": slug})
    assert archive not in html and delete not in html
    # The catigoal refresh says what it replaces.
    assert "Times, fields and teams of 2 imported matches that are still scheduled" in html
    assert "0 played or closed imported matches and 1 match added here are not touched" in html
    # The full to-do list is folded below "Needs you", which links it; a filter opens it.
    assert "data-open-todos" in html
    card = re.compile(r'<details class="panel card-block" id="todo-all"[^>]*>')
    assert not card.search(html).group(0).endswith(" open>")
    filtered = host_client.get(
        reverse("tournament:dashboard", kwargs={"slug": slug}), {"wide": "off"}
    ).content.decode()
    assert card.search(filtered).group(0).endswith(" open>")

    # Settings: archive and delete are here, with no reset of the setup options; both cancel
    # back to it.
    settings = host_client.get(edit)
    settings_html = settings.content.decode()
    assert f'href="{archive}"' in settings_html and f'href="{delete}"' in settings_html
    assert "Reset all setup options" not in settings_html and "data-opt-reset" not in settings_html
    assert host_client.get(delete).context["cancel_url"] == edit
    page = host_client.get(archive).content.decode()
    assert re.search(rf'href="{re.escape(edit)}"[^>]*>Cancel<', page)
