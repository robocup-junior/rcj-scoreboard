import re

import pytest
from django.test import Client
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, UserFactory
from core.web.nav_sections import _EXACT, _PREFIXES, resolve_section
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("view_name", "key"),
    [
        # Exact names a plain prefix would file under the wrong section.
        ("tournament:catigoal_refresh", "dashboard"),
        ("tournament:setup", "dashboard"),
        ("tournament:setup_leagues", "dashboard"),
        ("tournament:setup_days", "dashboard"),
        ("tournament:setup_plans", "dashboard"),
        ("tournament:setup_people", "dashboard"),
        ("tournament:setup_review", "dashboard"),
        ("tournament:setup_venue", "dashboard"),
        ("tournament:league_list", "leagues"),
        ("tournament:league_detail", "leagues"),
        ("soccer:stage_progress", "leagues"),
        ("soccer:stage_standings", "leagues"),
        ("soccer:match_edit", "results"),
        ("soccer:match_schedule", "soccer"),
        ("rescue:landing", "rescue"),
        ("rescue:people", "rescue"),
        ("onstage:landing", "onstage"),
        ("onstage:people", "onstage"),
        ("soccer:landing", "soccer"),
        ("soccer:people", "soccer"),
        ("soccer:ranking_overall", "soccer"),
        ("rescue:ranking_overall", "rescue"),
        ("tournament:locations", "fields"),
        ("tournament:locations_add", "fields"),
        ("tournament:field_types", "fields"),
        ("inspection:team", "inspection"),
        ("interviews:team", "interviews"),
        ("interviews:my_interviews", "my_interviews"),
        ("interviews:score", "my_interviews"),
        ("soccer:results_entry", "results"),
        ("tournament:team_event_edit", "calendar"),
        ("tournament:calendar", "calendar"),
        ("tournament:edit", "settings"),
        ("tournament:schedule_settings", "settings"),
        ("tournament:my_matches", "my_matches"),
        # Look-alike prefixes: referee availability vs field availability.
        ("tournament:calendar_referees", "calendar"),
        ("tournament:field_type_delete", "fields"),
        # The People area: every page under /people/ is one section.
        ("tournament:role_delete", "people"),
        ("tournament:qualification_edit", "people"),
        ("tournament:people_import", "people"),
        ("tournament:person_edit", "people"),
        ("tournament:applications_declined", "people"),
        ("tournament:application_decide", "people"),
        ("tournament:join_links", "people"),
        ("tournament:past_event_create", "people"),
        ("tournament:people", "people"),
    ],
)
def test_views_resolve_to_their_section(view_name, key):
    section = resolve_section(view_name)
    assert section is not None, view_name
    assert section.key == key


@pytest.mark.parametrize("view_name", [None, "core:home"])
def test_pages_outside_the_tournament_shell_have_no_section(view_name):
    assert resolve_section(view_name) is None


def _crumbs(response) -> str:
    body = response.content.decode()
    start = body.index('<nav class="crumbs"')
    return body[start : body.index("</nav>", start)]


def _trail(client, url) -> list[str]:
    """The crumb labels after "Home / <tournament>"."""
    labels = re.findall(r">([^<>]+)</(?:a|span)>", _crumbs(client.get(url)))
    return [label.strip() for label in labels if label.strip() != "/"][2:]


def test_the_crumbs_name_the_section_and_the_sidebar_follows_it(host_client, tournament, league):
    """Crumbs on a dozen pages of one tournament."""
    from tests.helpers import give_permission

    slug = {"slug": tournament.slug}
    # Every landing reverses from the slug alone.
    landings = {
        section.landing
        for section in (*_EXACT.values(), *(s for _, s in _PREFIXES))
        if section.landing
    }
    for landing in landings:
        assert reverse(landing, kwargs=slug), landing

    # A nested page shows its section and highlights the sidebar.
    referee = RefereeFactory(tournament=tournament)
    response = host_client.get(
        reverse("tournament:referee_matches", kwargs={**slug, "pk": referee.pk})
    )
    marker = reverse("tournament:referee_list", kwargs=slug)
    assert "Referees" in _crumbs(response)
    assert marker in _crumbs(response)
    assert f'side-tool active" href="{marker}"' in response.content.decode()

    # A section landing page shows its name unlinked.
    people = reverse("tournament:people", kwargs=slug)
    crumbs = _crumbs(host_client.get(people))
    assert "People" in crumbs
    assert f'href="{people}"' not in crumbs

    # The base template emits the section crumb once; pages must not repeat it.
    for view_name, label in [
        ("tournament:mail_compose", "Messages"),
        ("tournament:locations", "Fields &amp; rooms"),
    ]:
        crumbs = _crumbs(host_client.get(reverse(view_name, kwargs=slug)))
        assert crumbs.count(f">{label}</") == 1, view_name

    # The People crumb links Everyone for organizers and committees.
    assert f'href="{people}"' in _crumbs(host_client.get(reverse("tournament:roles", kwargs=slug)))
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    committee = Client()
    committee.force_login(chair)
    applications = reverse("tournament:applications", kwargs=slug)
    assert f'href="{people}"' in _crumbs(committee.get(applications))
    assert committee.get(people).status_code == 200

    # A sport page's trail follows the sidebar; the results desk button stays off Rescue pages.
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(league=rescue, name="Main", league_app="rescue", stage_type="line")
    assert _trail(host_client, reverse("soccer:results_entry", kwargs=slug)) == [
        "Soccer",
        "Enter results",
    ]
    runs = reverse("rescue:stage_runs", kwargs={**slug, "abbrev": "RL", "pk": stage.pk})
    assert _trail(host_client, runs) == ["Rescue", "RL", "Main", "Runs"]
    page = host_client.get(reverse("rescue:landing", kwargs=slug))
    assert "topbar-enter-results" not in page.content.decode()
