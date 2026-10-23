import pytest
from django.urls import reverse

from core.nav_sections import _EXACT, _PREFIXES, resolve_section
from core.tests.factories import LeagueFactory, StageFactory, VolunteerFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("view_name", "key"),
    [
        ("tournament:dashboard", "dashboard"),
        ("tournament:catigoal_refresh", "dashboard"),
        ("tournament:league_list", "leagues"),
        ("tournament:league_detail", "leagues"),
        ("tournament:stage_edit", "leagues"),
        ("tournament:entry_list", "leagues"),
        ("soccer:stage_progress", "leagues"),
        ("soccer:stage_standings", "leagues"),
        ("soccer:advance_preview", "leagues"),
        ("soccer:match_edit", "results"),
        ("tournament:team_list_all", "teams"),
        ("tournament:team_import", "teams"),
        ("tournament:referee_list", "referees"),
        ("tournament:referee_availability_create", "referees"),
        ("tournament:my_matches", "my_matches"),
        ("tournament:volunteer_list", "volunteers"),
        ("tournament:volunteer_setup", "volunteers"),
        ("tournament:volunteer_role_delete", "volunteers"),
        ("tournament:mail_sent_log", "mail"),
        ("tournament:mail_template_edit", "mail"),
        ("rescue:landing", "rescue"),
        ("rescue:rounds", "rescue"),
        ("rescue:volunteers", "rescue"),
        ("soccer:landing", "soccer"),
        ("soccer:volunteers", "soccer"),
        ("tournament:field_detail", "fields"),
        ("tournament:availability_create", "fields"),
        ("soccer:inspection_dashboard", "inspection"),
        ("soccer:robot_inspection", "inspection"),
        ("soccer:results_entry", "results"),
        ("tournament:edit", "settings"),
        ("tournament:schedule_settings", "settings"),
    ],
)
def test_views_resolve_to_their_section(view_name, key):
    section = resolve_section(view_name)
    assert section is not None, view_name
    assert section.key == key


@pytest.mark.parametrize("view_name", [None, "", "core:home", "accounts:login", "admin:index"])
def test_pages_outside_the_tournament_shell_have_no_section(view_name):
    assert resolve_section(view_name) is None


@pytest.mark.parametrize(
    "landing",
    sorted(
        {
            section.landing
            for section in (*_EXACT.values(), *(s for _, s in _PREFIXES))
            if section.landing
        }
    ),
)
def test_landing_urls_reverse_from_the_slug_alone(tournament, landing):
    assert reverse(landing, kwargs={"slug": tournament.slug})


def _crumbs(response) -> str:
    body = response.content.decode()
    start = body.index('<nav class="crumbs"')
    return body[start : body.index("</nav>", start)]


def test_a_nested_page_shows_its_section_and_highlights_the_sidebar(
    host_client, tournament, league
):
    referee = RefereeFactory(tournament=tournament)
    url = reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    response = host_client.get(url)
    crumbs = _crumbs(response)

    assert "Referees" in crumbs
    assert reverse("tournament:referee_list", kwargs={"slug": tournament.slug}) in crumbs
    body = response.content.decode()
    marker = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
    assert f'side-tool active" href="{marker}"' in body


def test_a_section_landing_page_shows_its_name_unlinked(host_client, tournament):
    url = reverse("tournament:volunteer_list", kwargs={"slug": tournament.slug})
    crumbs = _crumbs(host_client.get(url))
    assert '<span class="cur">Volunteers</span>' in crumbs
    assert f'href="{url}"' not in crumbs


def test_a_volunteer_edit_page_still_sits_under_volunteers(host_client, tournament):
    volunteer = VolunteerFactory(tournament=tournament)
    url = reverse("tournament:volunteer_edit", kwargs={"slug": tournament.slug, "pk": volunteer.pk})
    crumbs = _crumbs(host_client.get(url))
    assert "Volunteers" in crumbs
    assert reverse("tournament:volunteer_list", kwargs={"slug": tournament.slug}) in crumbs


def test_a_section_without_a_slug_only_landing_page_is_plain_text(host_client, tournament, league):
    """Inspection lives under a league, so its crumb must not try to reverse a URL."""
    url = reverse(
        "soccer:inspection_dashboard", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = host_client.get(url)
    assert response.status_code in (200, 404)  # 404 when the league has no inspection profile
    assert resolve_section("soccer:inspection_dashboard").landing is None


def _trail(client, url) -> list[str]:
    """The crumb labels after "Home / <tournament>"."""
    import re

    labels = re.findall(r">([^<>]+)</(?:a|span)>", _crumbs(client.get(url)))
    return [label.strip() for label in labels if label.strip() != "/"][2:]


def test_rescue_tool_pages_name_rescue_once(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    url = reverse("rescue:rounds", kwargs={"slug": tournament.slug})
    assert _trail(host_client, url) == ["Rescue", "Rounds"]


def test_a_stage_page_trail_follows_the_sidebar(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(league=league, name="Main", league_app="rescue", stage_type="line")
    kwargs = {"slug": tournament.slug, "abbrev": "RL", "pk": stage.pk}
    assert _trail(host_client, reverse("rescue:stage_runs", kwargs=kwargs)) == [
        "Rescue",
        "RL",
        "Main",
        "Runs",
    ]


def test_results_desk_sits_under_soccer_and_leaves_rescue_pages(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    desk = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    assert _trail(host_client, desk) == ["Soccer", "Enter results"]
    rescue_page = host_client.get(reverse("rescue:landing", kwargs={"slug": tournament.slug}))
    assert "topbar-enter-results" not in rescue_page.content.decode()
    soccer_page = host_client.get(reverse("soccer:landing", kwargs={"slug": tournament.slug}))
    assert "topbar-enter-results" in soccer_page.content.decode()


@pytest.mark.parametrize(
    ("view_name", "label"),
    [("tournament:mail_compose", "Mail"), ("rescue:fields", "Rescue")],
)
def test_the_section_label_appears_once_in_the_crumbs(host_client, tournament, view_name, label):
    """The base template emits the section crumb; pages must not repeat it."""
    crumbs = _crumbs(host_client.get(reverse(view_name, kwargs={"slug": tournament.slug})))
    assert crumbs.count(f">{label}</") == 1
