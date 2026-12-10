"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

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
    needy = _dashboard(host_client, tournament).split('<div data-todo-league="NDQ"')[1]
    assert re.search(r'<details class="panel card-block"[^>]*? open>', needy)
    assert "needed</span>" in needy.split("</summary>")[0]


def test_a_todo_card_with_nothing_needed_is_folded(host_client, tournament):
    from core.models import TodoDismissal
    from core.scopes import StaffSnapshot
    from core.setup.todo import TodoContext, league_todo
    from core.tests.factories import LeagueFactory

    league = LeagueFactory(tournament=tournament, abbrev="NDQ")
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True), leagues=[league])
    items = league_todo(league, ctx=ctx)
    needed = [item for item in items if item.required]
    assert needed and len(needed) < len(items)  # something optional stays
    for item in needed:  # dismissed: no longer open, so nothing needed is left
        TodoDismissal.objects.create(tournament=tournament, key=item.key)
    html = _dashboard(host_client, tournament)
    card = html.split('<div data-todo-league="NDQ"')[1].split("</details>")[0]
    opening = re.search(r'<details class="panel card-block"[^>]*>', card).group(0)
    assert not opening.endswith(" open>")
    assert "needed</span>" not in card.split("</summary>")[0]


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


def test_each_todo_card_and_settings_card_has_a_real_heading(host_client, tournament):
    from core.tests.factories import LeagueFactory

    LeagueFactory(tournament=tournament, name="Heading League", abbrev="HLQ")
    html = _dashboard(host_client, tournament)
    assert re.search(r'<h2 class="panel-title" id="todo-HLQ-title">Heading League', html)
    settings = host_client.get(reverse("tournament:edit", kwargs={"slug": tournament.slug}))
    assert re.search(
        r'<h2 class="panel-title" id="settings-basics-title">Basics', settings.content.decode()
    )


def test_delete_and_archive_belong_to_settings(host_client, tournament):
    slug = tournament.slug
    settings = reverse("tournament:edit", kwargs={"slug": slug})
    delete = host_client.get(reverse("tournament:delete", kwargs={"slug": slug}))
    assert delete.context["cancel_url"] == settings
    archive = host_client.get(reverse("tournament:archive", kwargs={"slug": slug}))
    html = archive.content.decode()
    assert re.search(rf'href="{re.escape(settings)}"[^>]*>Cancel<', html)
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert re.search(rf'class="side-item active" href="{re.escape(settings)}"', sidebar)


def test_the_dashboard_has_no_add_league_button_and_an_empty_leagues_card_says_so(
    client_for, tournament
):
    from core.tests.factories import LeagueFactory

    create = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    for role in ("host", "soccer.committee"):
        html = _dashboard(client_for(role), tournament)
        assert "No leagues yet." in html and create not in html, role
    LeagueFactory(tournament=tournament, abbrev="ALQ")
    assert create not in _dashboard(client_for("host"), tournament)


def test_the_settings_page_has_no_reset_for_the_setup_options(host_client, tournament):
    html = host_client.get(
        reverse("tournament:edit", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "data-setup-options" in html and "data-opt-chip" in html  # the markers stay
    assert "Reset all setup options" not in html and "data-opt-reset" not in html


def test_the_calendar_card_shows_the_first_five_events_in_published_order(host_client, tournament):
    import datetime as dt

    from core.publish.state import set_published
    from core.tests.factories import make_event_block

    day = (timezone.now() + dt.timedelta(days=2)).date()
    events = [
        make_event_block(
            tournament=tournament,
            kind="ceremony",
            name=f"Item {hour}",
            date=day,
            starts_at=dt.time(hour, 0),
            ends_at=dt.time(hour, 30),
        )
        for hour in range(8, 15)
    ]
    set_published(events, "publish")
    first = events[0]
    first.starts_at += dt.timedelta(hours=8)
    first.ends_at += dt.timedelta(hours=8)
    first.save(update_fields=["starts_at", "ends_at"])

    html = _dashboard(host_client, tournament)
    names = re.findall(r'<div class="event-name">([^<]+) <span', html)
    assert names == [f"Item {hour}" for hour in range(8, 13)]
    assert "2 more on the calendar." in html


@pytest.mark.parametrize("role", ["host", "soccer.committee"])
def test_the_staff_dashboard_is_one_column_tournament_then_leagues_then_the_work(
    client_for, tournament, role
):
    from core.models import JoinLink
    from core.tests.factories import LeagueFactory

    LeagueFactory(tournament=tournament, abbrev="OCQ", league_type="soccer")
    JoinLink.create_for(tournament, label="Helpers")
    html = _dashboard(client_for(role), tournament)
    assert 'class="dash-col"' in html and "dash-grid" not in html and "dash-side" not in html
    order = [
        html.index('id="tournament-facts"'),
        html.index('id="leagues-card"'),
        html.index('id="todo-dashboard"'),
        html.index('id="invite"'),  # a tool for the day: after the to-do cards
        html.index('id="next-events"'),
    ]
    assert order == sorted(order)
