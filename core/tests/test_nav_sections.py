import pytest
from django.urls import reverse

from core.nav_sections import _EXACT, _PREFIXES, resolve_section
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("view_name", "key"),
    [
        # Exact names a plain prefix would file under the wrong section.
        ("tournament:catigoal_refresh", "dashboard"),
        ("tournament:league_detail", "league_page"),
        ("soccer:stage_progress", "league_page"),
        ("soccer:stage_standings", "league_page"),
        ("soccer:results_entry", "results"),
        ("tournament:edit", "settings"),
        ("tournament:schedule_settings", "settings"),
        ("tournament:my_matches", "my_matches"),
        ("rescue:my_reviews", "my_reviews"),
        # Look-alike prefixes: referee availability vs field availability.
        ("tournament:referee_availability_create", "referees"),
        ("tournament:availability_create", "fields"),
        ("tournament:field_detail", "fields"),
        ("tournament:volunteer_role_delete", "volunteers"),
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


def test_a_nested_page_shows_its_section_and_highlights_the_sidebar(host_client, tournament):
    referee = RefereeFactory(tournament=tournament)
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    response = host_client.get(url)
    landing = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})

    assert landing in _crumbs(response)
    assert f'side-item active" href="{landing}"' in response.content.decode()


def test_a_section_landing_page_shows_its_name_unlinked(host_client, tournament):
    url = reverse("tournament:volunteer_list", kwargs={"slug": tournament.slug})
    crumbs = _crumbs(host_client.get(url))
    assert "Volunteers" in crumbs
    assert f'href="{url}"' not in crumbs


@pytest.mark.parametrize(
    ("view_name", "label"),
    [("tournament:mail_compose", "Mail"), ("rescue:fields", "Rescue")],
)
def test_the_section_label_appears_once_in_the_crumbs(host_client, tournament, view_name, label):
    """The base template emits the section crumb; pages must not repeat it."""
    crumbs = _crumbs(host_client.get(reverse(view_name, kwargs={"slug": tournament.slug})))
    assert crumbs.count(f">{label}</") == 1
