import re

import pytest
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


def test_landing_urls_reverse_from_the_slug_alone(tournament):
    landings = {
        section.landing
        for section in (*_EXACT.values(), *(s for _, s in _PREFIXES))
        if section.landing
    }
    for landing in landings:
        assert reverse(landing, kwargs={"slug": tournament.slug}), landing


def _crumbs(response) -> str:
    body = response.content.decode()
    start = body.index('<nav class="crumbs"')
    return body[start : body.index("</nav>", start)]


def test_a_nested_page_shows_its_section_and_highlights_the_sidebar(
    host_client, tournament, league
):
    referee = RefereeFactory(tournament=tournament)
    url = reverse("tournament:referee_matches", kwargs={"slug": tournament.slug, "pk": referee.pk})
    response = host_client.get(url)
    crumbs = _crumbs(response)

    assert "Referees" in crumbs
    assert reverse("tournament:referee_list", kwargs={"slug": tournament.slug}) in crumbs
    body = response.content.decode()
    marker = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
    assert f'side-tool active" href="{marker}"' in body


def test_a_section_landing_page_shows_its_name_unlinked(host_client, tournament):
    url = reverse("tournament:people", kwargs={"slug": tournament.slug})
    crumbs = _crumbs(host_client.get(url))
    assert "People" in crumbs
    assert f'href="{url}"' not in crumbs


def test_the_people_crumb_links_everyone_for_organizers_and_committees(
    client, host_client, tournament
):
    from tests.helpers import give_permission

    everyone = reverse("tournament:people", kwargs={"slug": tournament.slug})
    roles = reverse("tournament:roles", kwargs={"slug": tournament.slug})
    assert f'href="{everyone}"' in _crumbs(host_client.get(roles))
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)
    applications = reverse("tournament:applications", kwargs={"slug": tournament.slug})
    assert f'href="{everyone}"' in _crumbs(client.get(applications))
    assert client.get(everyone).status_code == 200


def _trail(client, url) -> list[str]:
    """The crumb labels after "Home / <tournament>"."""
    labels = re.findall(r">([^<>]+)</(?:a|span)>", _crumbs(client.get(url)))
    return [label.strip() for label in labels if label.strip() != "/"][2:]


@pytest.mark.parametrize(
    ("view_name", "stage_page", "expected"),
    [
        ("soccer:results_entry", False, ["Soccer", "Enter results"]),
        ("rescue:stage_runs", True, ["Rescue", "RL", "Main", "Runs"]),
    ],
)
def test_a_sport_page_trail_follows_the_sidebar(
    host_client, tournament, view_name, stage_page, expected
):
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(league=league, name="Main", league_app="rescue", stage_type="line")
    kwargs = {"slug": tournament.slug}
    if stage_page:
        kwargs |= {"abbrev": "RL", "pk": stage.pk}
    assert _trail(host_client, reverse(view_name, kwargs=kwargs)) == expected


@pytest.mark.parametrize(("sport", "shown"), [("rescue", False), ("soccer", True)])
def test_the_results_desk_button_stays_off_rescue_pages(host_client, tournament, sport, shown):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    page = host_client.get(reverse(f"{sport}:landing", kwargs={"slug": tournament.slug}))
    assert ("topbar-enter-results" in page.content.decode()) is shown


@pytest.mark.parametrize(
    ("view_name", "label"),
    [("tournament:mail_compose", "Messages"), ("tournament:locations", "Fields &amp; rooms")],
)
def test_the_section_label_appears_once_in_the_crumbs(host_client, tournament, view_name, label):
    """The base template emits the section crumb; pages must not repeat it."""
    crumbs = _crumbs(host_client.get(reverse(view_name, kwargs={"slug": tournament.slug})))
    assert crumbs.count(f">{label}</") == 1
